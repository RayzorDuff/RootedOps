#!/usr/bin/env python3
"""Deploy, upgrade, interrupt and roll back AgentWorks on a real systemd host that may be thrown away.

Creates an operator and three worker accounts, a broker configuration with a throwaway key and a Git checkout,
then drives ``agentworks_deploy.py`` exactly as an operator would. It contacts no provider and no GitHub.
The Omnigent control plane is not part of this run (``control_plane: false``).

    sudo python3 scripts/agentworks_deploy_acceptance.py --disposable-host
"""
from __future__ import annotations

import argparse
import http.server
import json
import os
from pathlib import Path
import pwd
import shutil
import sqlite3
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
BASELINE = "254d1751734cf54c1c44bf4081344a9f2e6726ad"  # the deployed first release (#333)
OPERATOR, WORKERS = "awoperator", ["ai-rooted", "ai-dank", "ai-edanks"]
LIBEXEC = Path("/usr/local/libexec/rootedops-github")
JOURNAL = Path("/var/lib/agentworks/journal.json")
UNIT = "rootedops-github-broker.service"


def run(*argv, check=True, env=None, cwd=None):
    done = subprocess.run(list(argv), capture_output=True, text=True, env=env, cwd=cwd)
    if check and done.returncode:
        raise RuntimeError(f"{' '.join(argv)}: {done.stdout[-2000:]}{done.stderr[-2000:]}")
    return done


def as_user(name, *argv, check=True):
    return run("runuser", "-u", name, "--", *argv, check=check, cwd="/")


def reassignment(expect, checkout, home):
    """Two repositories with unpublished work move from one real account to another (#212, #344)."""
    remotes = Path("/srv/agentworks-git")
    for name in ("one", "two"):
        run("git", "init", "-q", "--bare", "--shared=0777", "-b", "main", str(remotes / f"{name}.git"))
    run("chmod", "-R", "a+rwX", str(remotes))
    for account in ("ai-rooted", "ai-dank"):
        config = home[account] / ".gitconfig"
        config.write_text(f'[user]\n name = {account}\n email = {account}@localhost\n[safe]\n directory = *\n'
                          f'[url "file://{remotes}/"]\n insteadOf = https://github.com/example/\n')
        run("chown", f"{account}:{account}", str(config))
    sources = []
    for name in ("one", "two"):
        work = home["ai-rooted"] / "src" / name
        as_user("ai-rooted", "sh", "-c", f"""set -e
            git clone -q https://github.com/example/{name}.git {work} && cd {work}
            echo base > tracked.txt && git add -A && git commit -qm base && git push -q origin HEAD:main
            git switch -qc task && echo {name}-committed > committed.txt && git add -A && git commit -qm work
            echo {name}-uncommitted > tracked.txt""")
        sources.append({"path": str(work)})
    spec = Path("/root/reassign.json")
    spec.write_text(json.dumps({
        "task_id": "synthetic-task", "operator": OPERATOR, "approval_ref": "acceptance", "from_account": "ai-rooted",
        "to_account": "ai-dank", "harness": "codex", "session_id": "sess-1234", "session_status": "ended",
        "destination_root": str(home["ai-dank"] / "continued"), "grant": False, "settle_seconds": 0,
        "min_idle_seconds": 0, "workspaces": sources}))
    command = [sys.executable, str(checkout / "scripts/agentworks_reassign.py"), str(spec)]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    done = run(*command, "--apply", check=False, env=env, cwd="/")
    moved = home["ai-dank"] / "continued"
    expect("two repositories continue under another account", done.returncode == 0 and all(
        (moved / n / "tracked.txt").is_file() and (moved / n / "tracked.txt").read_text() == f"{n}-uncommitted\n"
        and (moved / n / "committed.txt").is_file() for n in ("one", "two")), done.stdout + done.stderr)
    expect("the continuation belongs to the destination account", all(
        (moved / n).is_dir() and (moved / n).stat().st_uid == pwd.getpwnam("ai-dank").pw_uid for n in ("one", "two")))
    expect("the source work is kept", all(
        (home["ai-rooted"] / "src" / n / "tracked.txt").read_text() == f"{n}-uncommitted\n" for n in ("one", "two")))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--disposable-host", action="store_true", required=True,
                        help="confirm this host runs nothing that matters")
    parser.parse_args(argv)
    if os.geteuid() != 0:
        print("run as root on a disposable host", file=sys.stderr)
        return 2
    if Path("/var/lib/agentworks").exists() or LIBEXEC.exists():
        print("this host already has AgentWorks; use a disposable one", file=sys.stderr)
        return 2
    results = {}

    def expect(name, condition, detail=""):
        results[name] = bool(condition)
        print(f"{'ok  ' if condition else 'FAIL'} {name} {'' if condition else str(detail)[-1500:]}", flush=True)

    for name in [OPERATOR, *WORKERS]:
        run("useradd", "--create-home", "--shell", "/bin/bash", name)
        run("loginctl", "enable-linger", name)
    home = {name: Path(pwd.getpwnam(name).pw_dir) for name in [OPERATOR, *WORKERS]}
    for name, path in home.items():
        path.chmod(0o750)
        for _ in range(60):
            if Path(f"/run/user/{pwd.getpwnam(name).pw_uid}/bus").exists():
                break
            time.sleep(0.5)
    for worker in WORKERS:
        files = {".omnigent/config.yaml": f"server: http://127.0.0.1:9\nhost:\n  host_id: h-{worker}\n  name: {worker}\n",
                 ".codex/auth.json": '{"synthetic": true}\n'}
        for relative, text in files.items():
            path = home[worker] / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        run("chown", "-R", f"{worker}:{worker}", str(home[worker]))

    key = Path("/etc/rootedops/github-app/private-key.pem")
    key.parent.mkdir(parents=True, mode=0o700)
    run("openssl", "genrsa", "-out", str(key), "2048")
    key.chmod(0o600)
    broker = Path("/etc/rootedops/github-broker")
    broker.mkdir(parents=True, mode=0o700)
    (broker / "config.json").write_text(json.dumps({
        "app_id": 1, "installation_id": 1, "private_key": str(key), "worker_accounts": WORKERS,
        "operator_accounts": [OPERATOR]}))

    checkout = home[OPERATOR] / "RootedOps"
    run("git", "-c", "safe.directory=*", "clone", "--quiet", "--no-local", str(ROOT), str(checkout))
    run("chown", "-R", f"{OPERATOR}:{OPERATOR}", str(checkout))

    def git(*args):
        return as_user(OPERATOR, "git", "-C", str(checkout), "-c", "user.name=t", "-c", "user.email=t@localhost",
                       *args).stdout.strip()

    def commit(path, addition):
        as_user(OPERATOR, "sh", "-c", f"printf '%s\\n' '{addition}' >> '{checkout / path}'")
        git("commit", "-qam", addition.strip("# "))
        return git("rev-parse", "HEAD")

    class Ready(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Ready)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Path("/etc/agentworks").mkdir(mode=0o700)
    Path("/etc/agentworks/deploy.json").write_text(json.dumps({
        "operator": OPERATOR, "workers": WORKERS, "source": str(checkout), "control_plane": False,
        "broker_health": False, "min_free_mb": 200,
        "readiness_urls": [f"http://127.0.0.1:{server.server_port}/health"]}))

    def deploy(sha, fault=None, command="deploy"):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        if fault:
            env["AGENTWORKS_DEPLOY_FAULT"] = fault
        extra = ["--approved-sha", sha] if sha else []
        done = run(sys.executable, str(checkout / "scripts/agentworks_deploy.py"), command, *extra,
                   check=False, env=env, cwd="/")
        try:
            return done.returncode, json.loads(done.stdout)
        except ValueError:
            return done.returncode, {"ok": False, "error": done.stdout + done.stderr}

    store = home[OPERATOR] / ".local/state/rootedops/orchestration.sqlite3"

    def held():
        with sqlite3.connect(f"file:{store}?mode=ro", uri=True) as db:
            return db.execute("SELECT 1 FROM meta WHERE key='maintenance_hold'").fetchone() is not None

    def stamp():
        try:
            return json.loads((LIBEXEC / "agentworks-release.json").read_text())["revision"]
        except OSError:
            return None

    def active():
        return run("systemctl", "is-active", UNIT, check=False).returncode == 0

    try:
        first = git("rev-parse", "HEAD")

        # Upgrade from the integration that is deployed today: unstamped files and a running broker.
        old = Path("/root/baseline")
        old.mkdir()
        run("sh", "-c", f"git -c safe.directory='*' -C '{ROOT}' archive {BASELINE} scripts config | tar -x -C {old}")
        run("bash", str(old / "scripts/install_omnigent_github_broker.sh"))
        run("systemctl", "daemon-reload")
        run("systemctl", "enable", "--now", UNIT)
        before = (LIBEXEC / "omnigent_github_broker.py").read_bytes()
        code, out = deploy(first)
        expect("upgrade from the deployed baseline", code == 0 and stamp() == first and active(), out)
        expect("work is resumed after success", code == 0 and not held(), out)
        dropin = home["ai-dank"] / ".config/systemd/user/omnigent-host.service.d/rootedops-github.conf"
        expect("worker host settings installed", dropin.is_file() and "--server" in dropin.read_text())
        code, out = deploy(None, command="rollback")
        expect("rollback restores the baseline files", code == 0 and stamp() is None and active()
               and (LIBEXEC / "omnigent_github_broker.py").read_bytes() == before and not dropin.exists(), out)

        # Fresh installation.
        run("bash", str(old / "scripts/install_omnigent_github_broker.sh"), "--uninstall", check=False)
        for worker in WORKERS:
            shutil.rmtree(home[worker] / ".config/systemd/user/omnigent-host.service.d", ignore_errors=True)
        shutil.rmtree("/var/lib/agentworks")
        for leftover in store.parent.glob(store.name + "*"):
            leftover.unlink()
        code, out = deploy(first)
        expect("fresh installation", code == 0 and stamp() == first and active() and store.is_file(), out)

        code, out = deploy(first)
        expect("repeating changes nothing", code == 0 and out.get("changed") == [], out)

        run("systemctl", "restart", UNIT)
        code, out = deploy(first)
        expect("healthy after a service restart", code == 0 and out.get("changed") == [] and active(), out)

        # Interrupted after the broker was replaced, then resumed by the same command.
        second = commit("scripts/omnigent_github_client.py", "# acceptance revision two")
        code, out = deploy(second, fault="broker")
        expect("an interrupted deployment keeps work held", code != 0 and held()
               and json.loads(JOURNAL.read_text())["status"] == "failed", out)
        third = commit("scripts/omnigent_github_client.py", "# acceptance revision three")
        code, out = deploy(third)
        expect("another release is refused while one is unfinished", code != 0 and "did not finish" in out["error"], out)
        git("checkout", "-q", second)
        code, out = deploy(second)
        expect("running again completes it", code == 0 and stamp() == second and not held(), out)

        # A failed step must leave a usable way back.
        git("checkout", "-q", third)
        code, out = deploy(third, fault="ready")
        expect("failure after installing is reported", code != 0 and stamp() == third and held(), out)
        code, out = deploy(None, command="rollback")
        expect("rollback after a failed upgrade restores the previous release",
               code == 0 and stamp() == second and active() and not held()
               and "revision three" not in (LIBEXEC / "omnigent_github_client.py").read_text(), out)

        # A store written by a newer release is refused before anything changes.
        with sqlite3.connect(store) as db:
            db.execute("UPDATE meta SET value='999' WHERE key='schema_version'")
        code, out = deploy(third)
        expect("a newer store is refused and nothing changes",
               code != 0 and "newer than this release" in out["error"] and stamp() == second, out)
        with sqlite3.connect(store) as db:
            db.execute("UPDATE meta SET value='1' WHERE key='schema_version'")

        for worker in WORKERS:
            expect(f"{worker}: cannot run operator commands",
                   as_user(worker, "rootedops-github", "list", check=False).returncode != 0)
            expect(f"{worker}: cannot read broker state or the store", all(
                as_user(worker, "test", "-r", str(p), check=False).returncode != 0
                for p in (Path("/var/lib/rootedops-github-broker"), store, key)))
        reassignment(expect, checkout, home)
        expect("backups are private", Path("/var/lib/agentworks/backups").is_dir() and as_user(
            "ai-rooted", "sh", "-c", "cat /var/lib/agentworks/backups/*/manifest.json", check=False).returncode != 0)
    finally:
        server.shutdown()
    print(json.dumps({"ok": bool(results) and all(results.values()), "checks": len(results)}))
    return 0 if results and all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
