#!/usr/bin/env python3
"""Deploy, upgrade, interrupt and roll back AgentWorks on a real systemd host that may be thrown away.

Creates an operator and three worker accounts, a broker configuration with a throwaway key and a Git checkout,
then drives ``agentworks_deploy.py`` exactly as an operator would. It contacts no provider and no GitHub.
``--control-plane`` adds a phase with the repository's Omnigent services and the rollout enabled.

    sudo python3 scripts/agentworks_deploy_acceptance.py --disposable-host
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import http.server
import json
import os
from pathlib import Path
import pwd
import secrets
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agentworks_fake_model as fake  # noqa: E402
import agentworks_omnigent as omni  # noqa: E402

SERVER_PORT, MODEL_PORT = 18977, 18978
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


BROKER_CONFIG = Path("/etc/rootedops/github-broker/config.json")
APPROVAL_KEY = Path("/etc/rootedops/github-broker/approval.pub.pem")
LAUNCH_SETTINGS = Path("/etc/agentworks/launch.json")
LAUNCH_SOCKET = "/run/rootedops-github-broker/launch/launch.sock"
PAGE = "http://127.0.0.1:18080/agentworks/launch"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_launch_settings(**changes):
    """Synthetic approval settings: a throwaway key and an identity provider that is never contacted."""
    if not APPROVAL_KEY.exists():
        run("openssl", "genrsa", "-out", "/root/approval.key", "2048")
        run("openssl", "rsa", "-in", "/root/approval.key", "-pubout", "-out", str(APPROVAL_KEY))
        APPROVAL_KEY.chmod(0o644)
    values = {"issuer": "https://id.acceptance.test/o/approval/", "client_id": "approval",
              "authorization_endpoint": "https://id.acceptance.test/authorize",
              "token_endpoint": "https://id.acceptance.test/token", "redirect_uri": PAGE,
              "public_key": str(APPROVAL_KEY), "approvers": ["acceptance-operator"],
              "hosts": {"0" * 32: "ai-rooted"}, **changes}
    LAUNCH_SETTINGS.write_text(json.dumps({k: v for k, v in values.items() if v is not None}))


def launch_options():
    """What the broker's launcher socket answers, or None while there is no launcher."""
    try:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(10)
            conn.connect(LAUNCH_SOCKET)
            conn.sendall(b'{"op": "launch-options", "args": {}}\n')
            return json.loads(conn.makefile("rb").readline()).get("result")
    except OSError:
        return None


def assignments():
    return as_user(OPERATOR, "/usr/local/bin/rootedops-github", "list").stdout


def certificate(directory, name):
    """A throwaway authority and a certificate for one name, on a disposable host."""
    directory.mkdir(mode=0o755, parents=True)
    # Python 3.13 and later verify strictly: the authority needs key usage, the leaf an authority key identifier.
    run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=acceptance CA",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-keyout", str(directory / "ca.key"), "-out", str(directory / "ca.pem"))
    run("openssl", "req", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={name}",
        "-keyout", str(directory / "key.pem"), "-out", str(directory / "csr.pem"))
    (directory / "ext").write_text(f"subjectAltName=DNS:{name}\nauthorityKeyIdentifier=keyid\n"
                                   "basicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\n")
    run("openssl", "x509", "-req", "-in", str(directory / "csr.pem"), "-CA", str(directory / "ca.pem"), "-CAkey",
        str(directory / "ca.key"), "-CAcreateserial", "-days", "2", "-extfile", str(directory / "ext"),
        "-out", str(directory / "cert.pem"))
    return directory


def serve_tls(address, directory, handler):
    import ssl
    try:
        server = http.server.ThreadingHTTPServer((address, 443), handler)
    except OSError as exc:  # name what holds the port, so that a runner image change is not a guess
        raise RuntimeError(f"cannot listen on {address}:443: {exc}\n{run('ss', '-ltnp', check=False).stdout}") from None
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(directory / "cert.pem", directory / "key.pem")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class ControlPlane:
    """The repository's own Omnigent services, run by the rollout tool exactly as in production.

    The pinned server and PostgreSQL images, OIDC enforced against a stand-in issuer with a throwaway
    certificate authority, and a private Compose override that only adds that trust file.
    """

    ISSUER = "auth.acceptance.test"

    def __init__(self, home, checkout):
        self.checkout, self.home = checkout, home[OPERATOR]
        tls = certificate(Path("/srv/agentworks-issuer"), self.ISSUER)
        (tls / "key.pem").chmod(0o600)
        issuer = f"https://{self.ISSUER}/application/o/omnigent/"
        document = json.dumps({"issuer": issuer, "authorization_endpoint": issuer + "authorize",
                               "token_endpoint": issuer + "token", "jwks_uri": issuer + "jwks"}).encode()

        class Issuer(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(document)))
                self.end_headers()
                self.wfile.write(document)

            def log_message(self, *args):
                pass

        gateway = run("docker", "network", "inspect", "bridge", "-f",
                      "{{(index .IPAM.Config 0).Gateway}}").stdout.strip()
        serve_tls(gateway, tls, Issuer)
        values = {"OMNIGENT_DB_PASSWORD": "ab" * 32, "OMNIGENT_OIDC_CLIENT_SECRET": "cd" * 32,
                  "OMNIGENT_OIDC_COOKIE_SECRET": "ef" * 32, "OMNIGENT_OIDC_CLIENT_ID": "acceptance",
                  "OMNIGENT_OIDC_ALLOWED_DOMAINS": "example.test", "OMNIGENT_OIDC_ISSUER": issuer,
                  "OMNIGENT_OIDC_ORIGIN_HOST": self.ISSUER}
        lines = (checkout / ".env.example").read_text().splitlines()
        lines = [f"{line.split('=')[0]}={values[line.split('=')[0]]}" if line.split("=")[0] in values else line
                 for line in lines]
        override = self.home / "acceptance-trust.yml"
        override.write_text(json.dumps({"services": {"omnigent": {
            "environment": {"SSL_CERT_FILE": "/etc/acceptance-ca.pem"},
            "volumes": [f"{tls}/ca.pem:/etc/acceptance-ca.pem:ro"]}}}))
        config = self.home / ".config/rootedops/omnigent-rollout.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({
            "kind": "rootedops.omnigent_rollout_config", "schema_version": 1, "compose_project": "awaccept",
            "repo_root": str(checkout), "docker": ["docker"], "compose_override_files": [str(override)],
            "health_timeout_seconds": 240}))
        (checkout / ".env").write_text("\n".join(lines) + "\n")
        for path in (checkout / ".env", config):
            path.chmod(0o600)
        run("chown", "-R", f"{OPERATOR}:{OPERATOR}", str(self.home / ".config"), str(override),
            str(checkout / ".env"))
        run("usermod", "-aG", "docker", OPERATOR)

    def rollout(self, *args):
        return as_user(OPERATOR, "env", f"HOME={self.home}", "bash",
                       str(self.checkout / "scripts/omnigent_rollout.sh"), *args, check=False)

    def api(self):
        token = run("docker", "exec", "omnigent", "python", "-c",
                    "import os; from omnigent.server.oidc import mint_session_token as mint; "
                    "print(mint('operator@example.test', bytes.fromhex(os.environ['OMNIGENT_OIDC_COOKIE_SECRET']),"
                    " 3600, 'oidc'))").stdout.strip()
        return omni.Api("http://127.0.0.1:18080", token)

    def healthy(self):
        return fake.wait(lambda: run("docker", "inspect", "-f", "{{.State.Health.Status}}", "omnigent",
                                     check=False).stdout.strip() == "healthy", 180)

    def conversations(self):
        return sorted(run("docker", "exec", "omnigent-postgres", "psql", "-U", "omnigent", "-d", "omnigent", "-Atc",
                          "SELECT encode(id, 'hex') FROM conversations ORDER BY id").stdout.split())

    def label(self):
        return run("docker", "inspect", "-f", '{{index .Config.Labels "acceptance.revision"}}', "omnigent",
                   check=False).stdout.strip()

    def close(self):
        run("sh", "-c", "docker rm -f omnigent omnigent-postgres; docker volume prune -af", check=False)


class FakeIdentityProvider:
    """The approval provider's token endpoint, over TLS under a name pointed at this disposable host.

    Like an edge filter it refuses the unnamed library default. It signs only codes this run issued.
    """

    HOST, ADDRESS = "id.acceptance.test", "127.77.0.2"

    def __init__(self):
        write_launch_settings()  # makes the signing key and the public key the broker trusts
        LAUNCH_SETTINGS.unlink()
        base = certificate(Path("/root/fake-identity"), self.HOST)
        trust(base, self.HOST, self.ADDRESS, "agentworks-identity")
        self.codes = codes = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                form = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
                if self.headers["User-Agent"].startswith("Python-urllib"):
                    status, data = 403, b"<html>blocked</html>"
                else:
                    asked = codes.pop(form.get("code"), None)
                    challenge = b64(hashlib.sha256(form.get("code_verifier", "").encode()).digest())
                    if asked and challenge == asked["code_challenge"] and form["redirect_uri"] == asked["redirect_uri"]:
                        status, data = 200, json.dumps({"id_token": signed(asked["nonce"])}).encode()
                    else:
                        status, data = 400, b'{"error": "invalid_grant"}'
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = serve_tls(self.ADDRESS, base, Handler)

    def consent(self, pending):
        """The operator approving exactly what the broker asked for."""
        asked = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(pending["authorize_url"]).query))
        code = secrets.token_hex(8)
        self.codes[code] = asked
        return launch("approve", state=asked["state"], code=code)


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def signed(nonce):
    now = int(time.time())
    claims = {"iss": "https://id.acceptance.test/o/approval/", "aud": "approval", "iat": now, "exp": now + 300,
              "auth_time": now - 5, "nonce": nonce, "sub": "acceptance-operator"}
    body = f"{b64(json.dumps({'alg': 'RS256'}).encode())}.{b64(json.dumps(claims).encode())}"
    signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", "/root/approval.key"], input=body.encode(),
                               capture_output=True, check=True).stdout
    return f"{body}.{b64(signature)}"


def trust(directory, name, address, label):
    shutil.copy(directory / "ca.pem", f"/usr/local/share/ca-certificates/{label}.crt")
    run("update-ca-certificates")
    with open("/etc/hosts", "a") as hosts:
        hosts.write(f"{address} {name}\n")


def launch(op, **args):
    """What the launch page sends to the broker's launcher socket."""
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(120)
        conn.connect(LAUNCH_SOCKET)
        conn.sendall(json.dumps({"op": "launch-" + op, "args": args}).encode() + b"\n")
        reply = json.loads(conn.makefile("rb").readline())
    if not reply.get("ok"):
        raise RuntimeError(f"launch-{op}: {reply.get('error')}")
    return reply["result"]


class FakeGit:
    """github.com on this disposable host: two real repositories behind the broker's live tokens."""

    def __init__(self, github, fixtures):
        self.root = Path("/srv/agentworks-github")
        self.heads = {}
        seed = Path("/root/seed")
        run("git", "init", "-q", "-b", "main", str(seed))
        (seed / "README.md").write_text("synthetic\n")
        run("git", "-C", str(seed), "add", "-A")
        run("git", "-C", str(seed), "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "seed")
        for name in github.repos:
            bare = self.root / f"{name}.git"
            run("git", "clone", "-q", "--bare", str(seed), str(bare))
            run("git", "-C", str(bare), "config", "http.receivepack", "true")
            self.heads[name] = run("git", "-C", str(bare), "rev-parse", "HEAD").stdout.strip()
        base = certificate(Path("/root/fake-git"), "github.com")
        trust(base, "github.com", "127.77.0.3", "agentworks-git-host")
        self.server = serve_tls("127.77.0.3", base, fixtures.GitHandler)
        self.server.github, self.server.root = github, str(self.root)


def worker_launches(expect, deploy, sha, home, git_host, identity, sessions):
    """A browser launch's steps on each real worker account, through the installed launcher (#212, #380)."""
    one, two = list(git_host.heads)[:2]
    hosts = {account: sessions.host(account) for account in home if account != OPERATOR}
    write_launch_settings(hosts={host: account for account, host in hosts.items()})
    code, out = deploy(sha)
    expect("the token endpoint is tested before the launch page is accepted",
           code == 0 and out["checks"].get("token_endpoint_refuses_invalid_code"), out)
    code, out = deploy(sha)
    expect("hosts running the installed launcher need no restart", code == 0 and out["restart_when_idle"] == [], out)

    for account, host in hosts.items():
        access = ["read"] if account == "ai-edanks" else ["develop"]
        wanted = {"host_id": host, "repositories": {one: access}, "primary": one}
        pending = launch("plan", **wanted)
        if pending["plan"]["action"] == "authorize":
            identity.consent(pending)
            pending = launch("plan", **wanted)
        plan = pending["plan"]
        approved = identity.consent(pending)
        path = plan["repositories"][one]["path"]
        sessions.api.call("POST", f"/hosts/{host}/directories", {"path": plan["workspace"]})
        request = {"url": f"https://github.com/{one}.git", "branch": "main", "path": path}
        sessions.api.call("POST", f"/hosts/{host}/repositories/clone", request)
        sessions.api.call("POST", f"/hosts/{host}/repositories/clone", request)  # a retry changes nothing
        session = fake.start_session(sessions.api, host, path)
        launch("bind", id=plan["launch_id"], bind_token=approved["bind_token"], session_id=session)

        def shell(command):
            def attempt():
                return sessions.api.call("POST", f"/sessions/{session}/resources/environments/default/shell",
                                         {"command": command, "timeout": 90})
            return fake.wait(attempt) or {"exit_code": None, "stdout": "", "stderr": "no runner"}

        shell("true")
        report = shell(f"cd {path} && rootedops-workspace check")
        unknown = [line for line in report["stdout"].splitlines() if line.startswith("UNKNOWN")]
        expect(f"{account}: before an agent process exists, only that is unverified", report["exit_code"] == 4
               and "\nFAIL" not in report["stdout"] and len(unknown) == 1
               and unknown[0].startswith("UNKNOWN harness process"), report)
        # A stand-in named claude that inherits the session's environment, as the real harness does.
        report = shell(f"cd {path} && {{ (exec -a claude sleep 60) >/dev/null 2>&1 & pid=$!; sleep 1; "
                       "rootedops-workspace check; code=$?; kill $pid; exit $code; }")
        expect(f"{account}: the session is ready once its agent process is verified", report["exit_code"] == 0
               and report["stdout"].strip().endswith("READY"), report)
        # Omnigent probes Git's untracked cache in the background when a session starts (mtime-test-*, index.lock).
        fake.wait(lambda: shell(f'cd {path} && test -z "$(git status --porcelain)" && test ! -e .git/index.lock')
                  ["exit_code"] == 0, 60)
        state = shell(f"cd {path} && id -un && git rev-parse HEAD && git status --porcelain && "
                      "git config --local user.email")["stdout"].split()
        # An identity the account already configured (an earlier phase does for two of them) is kept.
        email = as_user(account, "git", "config", "--global", "--get", "user.email", check=False).stdout.strip()
        expect(f"{account}: own account, exact clean commit and its own commit identity", state == [
            account, git_host.heads[one], email or f"{account}@users.noreply.github.com"], state)
        wrote = shell(f"cd {path} && git commit -q --allow-empty -m synthetic && "
                      f"git push -q origin HEAD:refs/heads/acceptance-{account}")
        expect(f"{account}: writes are {'refused' if access == ['read'] else 'accepted'} as approved",
               (wrote["exit_code"] != 0) == (access == ["read"]), wrote)
        outside = shell(f"cd {path} && git ls-remote https://github.com/{two}.git")
        expect(f"{account}: a repository outside the plan is refused", outside["exit_code"] != 0, outside)
        launch("revoke", id=plan["launch_id"], bind_token=approved["bind_token"])
        after = shell(f"cd {path} && git fetch origin")
        expect(f"{account}: revocation stops access and keeps the work", after["exit_code"] != 0
               and as_user(account, "test", "-d", path + "/.git", check=False).returncode == 0, after)

    code, out = deploy(None, command="rollback")
    expect("the launch page is rolled back again", code == 0 and launch_options() is None, out)
    LAUNCH_SETTINGS.unlink()


def launch_deployment(expect, deploy, sha, home, repository, held, journal, sessions=None):
    """Enabling the launch page, interrupted, failed and rolled back: nothing in use is lost (#368)."""
    workspace = home["ai-rooted"] / "kept-assignment"
    as_user("ai-rooted", "mkdir", str(workspace))
    as_user(OPERATOR, "/usr/local/bin/rootedops-github", "assign", "kept-assignment", "--account", "ai-rooted",
            "--workspace", str(workspace), "--repository", f"{repository}=read")
    kept = assignments()
    expect("an assignment exists before the launch page is enabled", "kept-assignment" in kept, kept)
    session = None
    if sessions:
        directory = home["ai-rooted"] / "kept-session"
        as_user("ai-rooted", "mkdir", str(directory))
        session = fake.start_session(sessions.api, sessions.host("ai-rooted"), str(directory))
        expect("a session is running before the launch page is enabled",
               fake.turn(sessions.api, session, "first"), sessions.output("ai-rooted"))
    configuration = digest(BROKER_CONFIG)

    def untouched():
        return digest(BROKER_CONFIG) == configuration and assignments() == kept

    write_launch_settings(approvers=None)
    before = journal()
    code, out = deploy(sha)
    expect("invalid launch settings are refused before anything changes", code != 0
           and "lacks approvers" in out.get("error", "") and untouched() and journal() == before and not held(), out)
    write_launch_settings()
    code, out = deploy(sha, command="preflight")
    expect("preflight reports the change without making it", code == 0
           and "root:launch_config" in out["would_change"] and untouched() and journal() == before, out)

    code, out = deploy(sha, fault="kill:broker")
    expect("a killed deployment leaves work and launches held", code < 0 and held()
           and journal()["status"] == "running" and (launch_options() or {}).get("held")
           and assignments() == kept, [code, out, launch_options()])
    code, out = deploy(None, command="rollback")
    expect("and rolls back to the configuration and assignments it had",
           code == 0 and untouched() and not held(), out)

    code, out = deploy(sha, fault="broker")
    expect("a failed launch deployment is reported", code != 0 and held() and assignments() == kept, out)
    code, out = deploy(sha)
    options = launch_options() or {}
    expect("running again enables the launcher and releases the hold", code == 0 and not held()
           and "hosts" in options and not options.get("held") and assignments() == kept, [out, options])
    code, out = deploy(None, command="rollback")
    expect("rolling back a completed launch deployment restores the configuration",
           code == 0 and untouched() and launch_options() is None and not held(), out)
    LAUNCH_SETTINGS.unlink()
    if session:
        expect("the running session still answers afterwards",
               fake.turn(sessions.api, session, "second"), sessions.output("ai-rooted"))


def launch_control_plane(expect, deploy, sha, plane, held):
    """The launch page on the real server image, through the rollout, and the documented way back (#368)."""
    rollout = plane.home / ".config/rootedops/omnigent-rollout.json"
    without = rollout.read_text()
    listed = json.loads(without)
    listed["compose_override_files"].append(str(plane.checkout / "docker/docker-compose.omnigent-launch.yml"))
    conversations, kept, configuration = plane.conversations(), assignments(), digest(BROKER_CONFIG)

    def served():
        try:
            with urllib.request.urlopen(PAGE, timeout=20) as response:
                return b"Start a worker" in response.read(65536)
        except urllib.error.URLError:
            return False

    def preserved():
        return set(conversations) <= set(plane.conversations()) and assignments() == kept

    write_launch_settings()
    code, out = deploy(sha)
    expect("launch settings without the server override are refused first", code != 0
           and "compose_override_files" in out.get("error", "") and digest(BROKER_CONFIG) == configuration
           and not held() and not served(), out)

    rollout.write_text(json.dumps(listed))
    as_user(OPERATOR, "chmod", "-R", "go-rwx", str(plane.checkout / "docker/omnigent"))  # as under umask 077
    code, out = deploy(sha, fault="ready")
    expect("a failure after the launch page is up is reported", code != 0 and held() and served() and preserved(),
           out)
    gate = plane.checkout / "docker/omnigent/enforcement/rootedops_launch.py"
    expect("mounted source from a private checkout was made readable, and only read", gate.stat().st_mode & 0o777
           == 0o644, oct(gate.stat().st_mode))
    rollout.write_text(without)
    code, out = deploy(None, command="rollback")
    expect("removing the override and rolling back restores the server and configuration", code == 0
           and not served() and digest(BROKER_CONFIG) == configuration and preserved() and plane.healthy()
           and not held(), out)

    rollout.write_text(json.dumps(listed))
    code, out = deploy(sha)
    expect("one command enables the launch page", code == 0 and out["checks"].get("launch_page_served")
           and served() and preserved(), out)
    hosts = plane.api().call("POST", "/agentworks/options", {})
    expect("a signed-in user reaches the broker through the server container",
           hosts.get("hosts") == {"0" * 32: "ai-rooted"} and not hosts.get("held"), hosts)
    refused = run("curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "-X", "POST", "-H",
                  "Content-Type: application/json", "-d", "{}", "http://127.0.0.1:18080/v1/agentworks/options")
    expect("an anonymous request is refused", refused.stdout.strip() == "401", refused.stdout)
    code, out = deploy(None, command="rollback")
    expect("a rollback that would leave the page up says so", code != 0
           and any("still has the launch page" in n for n in out.get("notes", [])) and preserved(), out)
    rollout.write_text(without)
    done = plane.rollout("apply", "--approved-sha", sha)
    expect("applying without the override removes the page", done.returncode == 0 and plane.healthy()
           and not served() and preserved(), done.stdout[-1500:] + done.stderr[-500:])
    LAUNCH_SETTINGS.unlink()


def control_plane(expect, deploy, git, commit, settings, plane):
    """One-command deployment with the Omnigent rollout enabled: data kept, service ready, way back (#337)."""
    base = git("rev-parse", "HEAD")
    done = plane.rollout("apply", "--approved-sha", base, "--allow-first-install")
    expect("the control plane is installed as production has it", done.returncode == 0 and plane.healthy(),
           done.stdout[-1500:] + done.stderr[-500:])
    refused = run("curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "http://127.0.0.1:18080/v1/sessions")
    expect("authentication is enforced", refused.stdout.strip() == "401", refused.stdout)
    made = plane.api().call("POST", "/imports", {"source": "claude", "external_session_id": "kept-1",
                                                 "title": "kept conversation", "items": [{
                                                     "type": "message", "response_id": "r1", "data": {
                                                         "role": "user", "content": [{
                                                             "type": "input_text", "text": "keep me"}]}}]})
    before = plane.conversations()
    expect("a conversation exists before the upgrade", made["session_id"] in before, before)

    settings(control_plane=True)
    path = plane.checkout / "docker/docker-compose.yml"
    text = path.read_text().replace('    profiles: ["omnigent"]\n    image: ${OMNIGENT_SERVER_IMAGE',
                                    '    profiles: ["omnigent"]\n    labels:\n      acceptance.revision: "two"\n'
                                    '    image: ${OMNIGENT_SERVER_IMAGE')
    path.write_text(text)
    git("commit", "-qam", "control plane change")
    upgraded = git("rev-parse", "HEAD")

    def kept():
        api = plane.api()
        text = api.call("GET", f"/sessions/{made['session_id']}/items")["data"]
        return set(before) <= set(plane.conversations()) and "keep me" in json.dumps(text)

    def journal():
        return json.loads(JOURNAL.read_text())

    code, out = deploy(upgraded)
    expect("one command rolls out the control plane", code == 0 and plane.label() == "two" and plane.healthy()
           and journal().get("control_plane_receipt"), out)
    expect("conversations survive the rollout", code == 0 and kept())
    saved = json.loads((Path(journal()["backup"]) / "manifest.json").read_text()) if journal().get("backup") else {}
    taken = saved.get("omnigent_backup") or {}
    expect("Omnigent was backed up and the dump restored before the change",
           taken.get("consistency") == "online-not-atomic" and Path(taken.get("backup", "")).is_dir(), saved)
    code, out = deploy(upgraded)
    expect("repeating does not recreate it", code == 0 and out.get("changed") == [], out)

    git("checkout", "-q", base)
    code, out = deploy(None, command="rollback")
    expect("rollback after a rollout succeeds and keeps the data", code == 0 and plane.healthy() and kept(), out)
    done = plane.rollout("apply", "--approved-sha", base)
    expect("applying the previous revision restores its definitions", done.returncode == 0 and plane.label() == ""
           and plane.healthy() and kept(), done.stdout[-1500:] + done.stderr[-500:])

    git("checkout", "-q", upgraded)
    code, out = deploy(upgraded, fault="ready")
    expect("a failure after the rollout is reported", code != 0 and plane.label() == "two", out)
    code, out = deploy(None, command="rollback")
    expect("and rolls back with the data intact", code == 0 and plane.healthy() and kept(), out)


class FakeGitHubHost:
    """Stands in for api.github.com on this disposable host, so the real broker's real health check runs.

    A local certificate authority is added to the system trust store and the name is pointed at this machine.
    Never use on a host that matters.
    """

    def __init__(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("broker_fixtures",
                                                      ROOT / "tests/test_omnigent_github_broker.py")
        fixtures = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixtures)
        self.heads = heads = {}

        class Repositories(fixtures.FakeGitHub):
            def __call__(self, path, token, method="GET", payload=None):
                name = "/".join(path.split("?")[0].split("/")[2:4])
                if method == "GET" and path.startswith("/repos/") and name in heads:
                    if "/commits/" in path:
                        return {"sha": heads[name]}
                    return {"full_name": name, "default_branch": "main"}
                return super().__call__(path, token, method, payload)

        self.fixtures = fixtures
        self.github, self.repository = Repositories(), fixtures.ONE
        base = certificate(Path("/root/fake-github"), "api.github.com")
        shutil.copy(base / "ca.pem", "/usr/local/share/ca-certificates/agentworks-acceptance.crt")
        run("update-ca-certificates")
        with open("/etc/hosts", "a") as hosts:
            hosts.write("127.0.0.1 api.github.com\n")
        github = self.github

        class Handler(http.server.BaseHTTPRequestHandler):
            def handle_api(self):
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length)) if length else None
                token = self.headers.get("Authorization", "").split()[-1:]
                try:
                    status, value = 200, github(self.path, token and token[0], self.command, payload)
                except Exception as exc:  # noqa: BLE001 - reported to the caller as GitHub would
                    status, value = 422, {"message": str(exc)}
                data = json.dumps(value).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_DELETE = handle_api

            def log_message(self, *args):
                pass

        self.server = serve_tls("127.0.0.1", base, Handler)


def app_permissions(expect, deploy, sha, github):
    """Deployment acceptance fails when the installation cannot serve an authorized scope (#317)."""
    run("runuser", "-u", OPERATOR, "--", "/usr/local/bin/rootedops-github", "authorize-repo", github.repository,
        "--account", "ai-rooted", "--profile", "workflows", cwd="/")
    code, out = deploy(sha)
    expect("acceptance verifies the installation against authorized scopes",
           code == 0 and out["checks"].get("github_app_permissions_cover_scopes"), out)
    granted = github.github.granted.pop("workflows")
    code, out = deploy(sha)
    expect("a permission the installation has not accepted fails acceptance",
           code != 0 and "workflows:write" in out.get("error", ""), out)
    github.github.granted["workflows"] = granted
    code, out = deploy(sha)
    expect("accepting it clears the failure", code == 0, out)


class Sessions:
    """A real Omnigent server, a fake model, and one real host per account through the installed launcher."""

    def __init__(self, omnigent, home):
        self.omnigent, self.home, self.base = Path(omnigent), home, Path("/srv/agentworks-omnigent")
        self.base.mkdir(mode=0o755)
        self.base.chmod(0o755)
        self.log = self.base / "model.log"
        self.processes, self.connected = [], {}
        agent = fake.write_agent(self.base / "agents")
        with open(agent / "config.yaml", "a") as spec:  # the shell route needs an OS environment, as native agents have
            spec.write("os_env:\n  type: caller_process\n  cwd: .\n  sandbox:\n    type: none\n")
        env = {"PATH": f"{self.omnigent.parent}:/usr/bin:/bin", "HOME": str(self.base / "home"),
               "OMNIGENT_DATA_DIR": str(self.base / "data"), "OMNIGENT_CONFIG_HOME": str(self.base / "config"),
               "OMNIGENT_BUILTIN_AGENT_DIRS": str(agent)}
        for key in ("HOME", "OMNIGENT_DATA_DIR", "OMNIGENT_CONFIG_HOME"):
            Path(env[key]).mkdir()
        self.spawn("model", [sys.executable, str(ROOT / "scripts/agentworks_fake_model.py"), str(MODEL_PORT),
                             str(self.log)])
        self.spawn("server", [str(self.omnigent), "server", "--host", "127.0.0.1", "--port", str(SERVER_PORT),
                              "--no-open"], env)
        self.api = omni.Api(f"http://127.0.0.1:{SERVER_PORT}")
        if not fake.wait(lambda: self.api.call("GET", "/sessions")):
            raise RuntimeError("the server did not start: " + self.output("server"))

    def spawn(self, name, argv, env=None):
        with open(self.base / f"{name}.log", "w") as log:
            self.processes.append(subprocess.Popen(argv, env=env, stdout=log, stderr=subprocess.STDOUT, cwd="/",
                                                   start_new_session=True))

    def output(self, name):
        return (self.base / f"{name}.log").read_text()[-2000:]

    def host(self, account):
        if account in self.connected:
            return self.connected[account]
        env = dict(fake.model_environment(MODEL_PORT), HOME=str(self.home[account]), USER=account,
                   PATH=f"{self.omnigent.parent}:/usr/local/bin:/usr/bin:/bin",
                   OMNIGENT_HOST_ID=f"{pwd.getpwnam(account).pw_uid:032x}", OMNIGENT_HOST_NAME=f"accept-{account}")
        self.spawn(account, ["runuser", "-u", account, "--", "env", "-i", *[f"{k}={v}" for k, v in env.items()],
                             str(self.omnigent.parent / "python"), "-P",
                             str(LIBEXEC / "omnigent_github_host.py"), "--server",
                             f"http://127.0.0.1:{SERVER_PORT}"])
        found = fake.wait(lambda: fake.hosts(self.api).get(f"accept-{account}"))
        if not found:
            raise RuntimeError(f"{account} host did not connect: " + self.output(account))
        self.connected[account] = found
        return found

    def close(self):
        for process in reversed(self.processes):
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass


def reassignment(expect, home, sessions=None):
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
    session_id, session_status = "sess-1234", "ended"
    if sessions:
        source = sessions.host("ai-rooted")
        session_id = fake.start_session(sessions.api, source, sources[0]["path"])
        expect("a real turn runs on the source account's host",
               fake.turn(sessions.api, session_id, "remember the zebrafinch"), sessions.output("ai-rooted"))
        sessions.api.call("POST", f"/sessions/{session_id}/events", {"type": "stop_session"})
        session_status = "idle"
    spec = Path("/root/reassign.json")
    spec.write_text(json.dumps({
        "task_id": "synthetic-task", "operator": OPERATOR, "approval_ref": "acceptance", "from_account": "ai-rooted",
        "to_account": "ai-dank", "harness": "codex", "session_id": session_id, "session_status": session_status,
        "destination_root": str(home["ai-dank"] / "continued"), "grant": False, "settle_seconds": 0,
        "min_idle_seconds": 0, "workspaces": sources}))
    command = [sys.executable, "/var/lib/agentworks/current/scripts/agentworks_reassign.py", str(spec)]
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
    if sessions:
        destination = sessions.host("ai-dank")
        done = run(sys.executable, "/var/lib/agentworks/current/scripts/agentworks_omnigent.py", "--server",
                   sessions.api.base[:-3], "continue", session_id, "--host-id", destination, "--workspace",
                   str(moved / "one"), "--apply", check=False, env=env, cwd="/")
        out = json.loads(done.stdout or "{}")
        fork = out.get("continuation")
        expect("the conversation is launched on the other account's host", out.get("launched"), done.stdout)
        if out.get("launched"):
            asked = len(fake.requests(sessions.log))
            replied = fake.turn(sessions.api, fork, "what did I ask before?")
            state = sessions.api.call("GET", f"/sessions/{fork}")
            expect("a turn runs there in the recovered workspace", replied and state["host_id"] == destination
                   and state["workspace"] == str(moved / "one"), [state.get("status"), sessions.output("ai-dank")])
            expect("the model receives the earlier conversation",
                   any("zebrafinch" in body for body in fake.requests(sessions.log)[asked:]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--disposable-host", action="store_true", required=True,
                        help="confirm this host runs nothing that matters")
    parser.add_argument("--omnigent", help="omnigent 0.24.0 command, readable by every account, for real sessions")
    parser.add_argument("--control-plane", action="store_true",
                        help="also run the Omnigent services with Docker and deploy with the rollout enabled")
    args = parser.parse_args(argv)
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
        "app_id": 7, "installation_id": 5, "private_key": str(key), "worker_accounts": WORKERS,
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
    def settings(*, control_plane=False):
        urls = [f"http://127.0.0.1:{server.server_port}/health"]
        Path("/etc/agentworks/deploy.json").write_text(json.dumps({
            "operator": OPERATOR, "workers": WORKERS, "source": str(checkout), "control_plane": control_plane,
            "min_free_mb": 200,
            "readiness_urls": urls + (["http://127.0.0.1:18080/health"] if control_plane else [])}))

    settings()

    def journal():
        return json.loads(JOURNAL.read_text())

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
        github = FakeGitHubHost()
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
        app_permissions(expect, deploy, second, github)
        identity = FakeIdentityProvider()
        sessions = Sessions(args.omnigent, home) if args.omnigent else None
        try:
            reassignment(expect, home, sessions)
            if sessions:
                git_host = FakeGit(github.github, github.fixtures)
                github.heads.update(git_host.heads)
                worker_launches(expect, deploy, second, home, git_host, identity, sessions)
            launch_deployment(expect, deploy, second, home, github.repository, held, journal, sessions)
        finally:
            if sessions:
                sessions.close()
        expect("backups are private", Path("/var/lib/agentworks/backups").is_dir() and as_user(
            "ai-rooted", "sh", "-c", "cat /var/lib/agentworks/backups/*/manifest.json", check=False).returncode != 0)
        if args.control_plane:
            plane = ControlPlane(home, checkout)
            try:
                control_plane(expect, deploy, git, commit, settings, plane)
                launch_control_plane(expect, deploy, git("rev-parse", "HEAD"), plane, held)
            finally:
                plane.close()
    finally:
        server.shutdown()
    print(json.dumps({"ok": bool(results) and all(results.values()), "checks": len(results)}))
    return 0 if results and all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
