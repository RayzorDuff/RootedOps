#!/usr/bin/env python3
"""The supervised launch against a real Omnigent 0.24.0 server and host daemon (#368).

Disposable environments only (GitHub-hosted CI): it starts a server and a host.
The page script, server route, broker, host launcher, native clone, session,
runner environment and Git transport are real, as are agent admission, session
deletion revoking access, and an automation request through approval. GitHub's API, ``gh``, the model
and the identity provider are stand-ins, and the browser DOM is minimal, so this
does not qualify a real browser, a native harness or live GitHub access.

With ``--isolated`` the server enforces conversation isolation and the browser and host are signed in as a
non-administrator worker identity, which is how a development launch has to be made once it is activated (#368).
The approver at the identity provider stays a different subject.

Usage: ``omnigent_launch_acceptance.py --omnigent /path/to/venv/bin/omnigent [--isolated]``
"""

import argparse
import http.cookiejar
import http.server
import importlib.util
import json
import os
from pathlib import Path
import pwd
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fx = _load("launch_fixtures", ROOT / "tests/test_omnigent_launch.py")
fake = _load("fake_model", ROOT / "scripts/agentworks_fake_model.py")
br, run, ONE = fx.br, fx.run, fx.ONE
GitHandler = fx.fx.GitHandler
HOST_ID = f"{1:032x}"
APPROVER, PASSWORD = "operator", "synthetic-password-1234"
WORKER = "ai-synthetic"
TASK = "Synthetic zebrafinch task: report the README."


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--omnigent", required=True)
    parser.add_argument("--isolated", action="store_true")
    options = parser.parse_args(argv)
    omnigent = Path(options.omnigent)
    base = Path(tempfile.mkdtemp(prefix="agentworks-launch-")).resolve()
    home, served, libexec = base / "home", base / "served", base / "libexec"
    for path in (home, base / "data", base / "config", served, libexec / "shims", base / "bin"):
        path.mkdir(parents=True)
    checks, processes = {}, []
    account = pwd.getpwuid(os.getuid()).pw_name  # the worker is whoever runs this; the page checks it

    def expect(name, condition, detail=""):
        checks[name] = bool(condition)
        print(f"{'ok  ' if condition else 'FAIL'} {name} {'' if condition else str(detail)[-1500:]}", flush=True)

    # A TLS Git server that accepts only the broker's live tokens.
    cert, key = base / "tls.pem", base / "tls.key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-keyout", str(key),
                    "-out", str(cert), "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1"],
                   check=True, capture_output=True)
    clean = {"PATH": "/usr/bin:/bin", "HOME": str(home), "GIT_AUTHOR_NAME": "f", "GIT_COMMITTER_NAME": "f",
             "GIT_AUTHOR_EMAIL": "f@example.invalid", "GIT_COMMITTER_EMAIL": "f@example.invalid"}
    bare = served / "RayzorDuff/One.git"
    bare.mkdir(parents=True)
    run(bare, "git", "init", "-q", "--bare", "-b", "main", env=clean)
    seed = base / "seed"
    run(base, "git", "clone", "-q", str(bare), str(seed), env=clean)
    (seed / "README.md").write_text("synthetic\n")
    for args in (["add", "."], ["commit", "-qm", "seed"], ["push", "-q", "origin", "HEAD:main"]):
        run(seed, "git", *args, env=clean)
    github = fx.GitHubWithRefs()
    github.sha = run(seed, "git", "rev-parse", "HEAD", env=clean).stdout.strip()
    web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GitHandler)
    web.github, web.root = github, str(served)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    web.socket = context.wrap_socket(web.socket, server_side=True)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    git_host = f"127.0.0.1:{web.server_port}"

    # The installed layout under a temporary directory, pointed at the stand-ins.
    broker_socket, launch_socket = base / "broker.sock", base / "launch.sock"
    fake_gh = base / "bin/real-gh"
    fake_gh.write_text("#!/usr/bin/python3\nimport os,sys\n"
                       "assert os.environ['GH_TOKEN'].startswith('ghs_synthetic_')\n"
                       "print(sys.argv[2].removeprefix('repos/') if sys.argv[1]=='api' else '{}')\n")
    fake_gh.chmod(0o755)
    client = (ROOT / "scripts/omnigent_github_client.py").read_text()
    for old, new in (('SOCKET = "/run/rootedops-github-broker/broker.sock"', f"SOCKET = {str(broker_socket)!r}"),
                     ('LIBEXEC = "/usr/local/libexec/rootedops-github"', f"LIBEXEC = {str(libexec)!r}"),
                     ('REAL_GH = "/usr/bin/gh"', f"REAL_GH = {str(fake_gh)!r}"),
                     ('HOST, SCHEME = "github.com", "https"', f'HOST, SCHEME = {git_host!r}, "https"')):
        assert old in client, old
        client = client.replace(old, new)
    (libexec / "omnigent_github_client.py").write_text(client)
    (libexec / "omnigent_github_client.py").chmod(0o755)
    shutil.copy(ROOT / "scripts/omnigent_github_host.py", libexec)
    for link in (libexec / "git-credential-rootedops", libexec / "shims/gh", libexec / "shims/rootedops-workspace"):
        link.symlink_to(libexec / "omnigent_github_client.py")

    signer = fx.Signer(base)
    provider = fx.IdentityProvider(signer)  # codes are consented through the page driver, redeemed by the broker

    class Provider(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            form = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
            try:
                if self.path == "/consent":
                    code, state = provider.consent(form["url"])
                    reply, status = {"code": code, "state": state}, 200
                else:
                    reply, status = provider(self.path, form), 200
            except (OSError, KeyError):
                reply, status = {"error": "invalid_grant"}, 400
            body = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    idp = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=idp.serve_forever, daemon=True).start()
    idp_url = f"http://127.0.0.1:{idp.server_port}"
    broker = br.Broker(
        {"app_id": 7, "installation_id": 5, "private_key": "/nonexistent", "worker_accounts": [account],
         "state_dir": str(base / "state"), "run_dir": str(base / "run"),
         "launch": {"issuer": fx.ISSUER, "client_id": fx.CLIENT, "public_key": str(signer.public),
                    "authorization_endpoint": "https://auth.example.invalid/authorize",
                    "token_endpoint": f"{idp_url}/token", "redirect_uri": "http://127.0.0.1/agentworks/launch",
                    "approvers": ["subject-1"], "hosts": {HOST_ID: account}, "server_uid": os.getuid(),
                    "templates": {"synthetic": {"host_id": HOST_ID, "repositories": {ONE: ["read"]},
                                                "primary": ONE, "hours": 1}}}},
        api=github, sign=lambda: "jwt", accounts={account: os.getuid()}, home_of=lambda name: str(home))
    for path, launcher in ((broker_socket, False), (launch_socket, True)):
        server = br.Server(path, broker, launcher=launcher)
        threading.Thread(target=server.serve_forever, daemon=True).start()

    port, model_port, log = free_port(), free_port(), base / "model.log"
    url = f"http://127.0.0.1:{port}"
    agent = fake.write_agent(base / "agents")
    with open(agent / "config.yaml", "a") as spec:  # the shell route needs an OS environment, as native agents have
        spec.write("os_env:\n  type: caller_process\n  cwd: .\n  sandbox:\n    type: none\n")
    # An agent this host cannot run, as on ai-dank with 0.1.2: no Claude login in the temporary HOME.
    unusable = base / "agents/synthetic-unusable"
    unusable.mkdir(parents=True)
    (unusable / "config.yaml").write_text(json.dumps({
        "spec_version": 1, "name": "synthetic-unusable", "instructions": "synthetic",
        "executor": {"type": "omnigent", "config": {"harness": "claude-native"}}}))
    common = {"PATH": f"{omnigent.parent}:/usr/local/bin:/usr/bin:/bin", "HOME": str(home),
              "OMNIGENT_DATA_DIR": str(base / "data"), "OMNIGENT_CONFIG_HOME": str(base / "config")}
    server_env = dict(common, PYTHONPATH=str(ROOT / "docker/omnigent/enforcement"),
                      ROOTEDOPS_LAUNCH_SOCKET=str(launch_socket), OMNIGENT_BUILTIN_AGENT_DIRS=f"{agent}:{unusable}",
                      ROOTEDOPS_LIFECYCLE_STATE=str(base / "lifecycle"),
                      OMNIGENT_AUTH_ENABLED="1", OMNIGENT_AUTH_PROVIDER="accounts",
                      OMNIGENT_ACCOUNTS_COOKIE_SECRET="ab" * 32, OMNIGENT_ACCOUNTS_BASE_URL=url,
                      OMNIGENT_ACCOUNTS_INIT_ADMIN_USERNAME=APPROVER,
                      OMNIGENT_ACCOUNTS_INIT_ADMIN_PASSWORD=PASSWORD)

    if options.isolated:
        policy = base / "isolation.json"
        policy.write_text(json.dumps({"kind": "rootedops.isolation_policy", "schema_version": 1,
                                      "operators": [APPROVER], "workers": [WORKER]}))
        server_env.update(ROOTEDOPS_ISOLATION="enforce", ROOTEDOPS_ISOLATION_POLICY=str(policy))

    def spawn(name, args, env):
        with open(base / f"{name}.log", "w") as out:
            processes.append(subprocess.Popen(args, env=env, stdout=out, stderr=subprocess.STDOUT, cwd="/",
                                              start_new_session=True))

    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def request(method, path, body=None, *, headers=None, authenticated=True):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(url + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", "Origin": url, **(headers or {})})
        try:
            with (opener.open if authenticated else urllib.request.urlopen)(req, timeout=30) as response:
                text = response.read().decode()
                return response.status, (json.loads(text) if text[:1] in "{[" else text)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    try:
        spawn("model", [sys.executable, str(ROOT / "scripts/agentworks_fake_model.py"), str(model_port), str(log)],
              common)
        spawn("server", [str(omnigent), "server", "--host", "127.0.0.1", "--port", str(port), "--no-open"],
              server_env)
        login = fake.wait(lambda: request("POST", "/auth/login",
                                          {"username": APPROVER, "password": PASSWORD})[0] == 200)
        expect("a real server with authentication and the launch route starts", login)
        user = APPROVER
        if options.isolated:  # the administrator creates the worker, then the browser signs in as it
            user = WORKER
            invite = request("POST", "/auth/invite", {})[1]["token"]
            request("POST", "/auth/register", {"invite": invite, "username": user, "password": PASSWORD},
                    authenticated=False)
            jar.clear()
            signed = request("POST", "/auth/login", {"username": user, "password": PASSWORD})
            expect("the browser is signed in as a worker identity that is not an administrator",
                   signed[0] == 200 and request("GET", "/v1/me")[1].get("user_id") == user
                   and not request("GET", "/v1/me")[1].get("is_admin"), request("GET", "/v1/me"))
        cookie = "; ".join(f"{c.name}={c.value}" for c in jar)
        token = next(c.value for c in jar if "session" in c.name)
        # The host connects as the signed-in test user.
        tokens = base / "data/auth_tokens.json"
        tokens.write_text(json.dumps({url: {"token": token, "user_id": user, "expires_at": time.time() + 3600}}))
        tokens.chmod(0o600)
        host_env = dict(common, **fake.model_environment(model_port), OMNIGENT_HOST_ID=HOST_ID,
                        OMNIGENT_HOST_NAME="accept-host", GIT_SSL_CAINFO=str(cert),
                        OMNIGENT_RUNNER_ENV_PASSTHROUGH="GIT_SSL_CAINFO,OPENAI_API_KEY,OPENAI_BASE_URL")
        spawn("host", [str(omnigent.parent / "python"), "-P", str(libexec / "omnigent_github_host.py"),
                       "--server", url], host_env)
        online = fake.wait(lambda: any(h["status"] == "online"
                                       for h in request("GET", "/v1/hosts")[1]["hosts"]))
        expect("the launcher-wrapped host daemon connects", online)

        status, page = request("GET", "/agentworks/launch")
        expect("the launch page is served ahead of the web application", status == 200 and "Start a worker" in page,
               page)
        expect("an unauthenticated caller is refused",
               request("POST", "/v1/agentworks/options", {}, authenticated=False)[0] == 401)
        expect("a cross-origin request is refused", request(
            "POST", "/v1/agentworks/options", {}, headers={"Origin": "https://evil.invalid"})[0] == 403)
        status, plan = request("POST", "/v1/agentworks/plan", {
            "host_id": HOST_ID, "repositories": {ONE: ["develop"]}, "primary": ONE, "hours": 1,
            "agent": next(a["id"] for a in request("GET", "/v1/agents")[1]["data"] if a["name"] == fake.AGENT)})
        asked = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(plan["authorize_url"]).query))
        refused = request("POST", "/v1/agentworks/approve", {"state": asked["state"], "code": token})
        expect("an Omnigent token cannot approve a launch", status == 200 and refused[0] == 409
               and not broker.assignments() and not broker.repositories(), refused)
        status, html = request("GET", "/", headers={"Accept": "text/html"})
        expect("the web application offers a way to the launch page", status == 200
               and "/agentworks/nav.js" in html and "</html>" in html, html)
        expect("the navigation script is served",
               "Start a worker" in request("GET", "/agentworks/nav.js")[1])

        driver = base / "driver.json"
        driver.write_text(json.dumps({
            "server": url, "cookie": cookie, "gitHost": git_host, "repository": ONE, "agent": fake.AGENT,
            "task": TASK, "consent": f"{idp_url}/consent", "script": str(ROOT / "docker/omnigent/enforcement/launch_ui/launch.js"),
            "result": str(base / "result.json")}))
        done = subprocess.run(["node", str(ROOT / "tests/omnigent_launch_page_driver.js"), str(driver)],
                              capture_output=True, text=True, timeout=600, check=False)
        print(done.stdout)
        expect("the page completes plan, approval, clone, session, bind, checks, task, renewal and revocation",
               done.returncode == 0, done.stderr)
        if done.returncode == 0:
            result = json.loads((base / "result.json").read_text())
            path = result["plan"]["repositories"][ONE]["path"]
            session = request("GET", f"/v1/sessions/{result['session']}")[1]
            expect("the session runs in the approved checkout on the approved host",
                   session["workspace"] == path and session["host_id"] == HOST_ID, session)
            expect("the task reached the harness",
                   fake.wait(lambda: "zebrafinch" in log.read_text(), 60), "no model request")
            items = request("GET", f"/v1/sessions/{result['session']}/items?limit=100")[1]["data"]
            said = [i for i in items if (i.get("role") or i.get("data", {}).get("role")) == "user"]
            sessions = request("GET", "/v1/sessions?limit=100")[1]["data"]
            expect("lost replies are retried without a second clone, session or task",
                   "synthetic lost reply" in done.stdout and len(said) == 1 and len(sessions) == 1,
                   (len(said), len(sessions)))
            expect("the task is the first thing the worker was told: no wait-for-authorization turn",
                   "zebrafinch" in json.dumps(said[:1]) and "Workspace prepared by AgentWorks" in json.dumps(said[:1]),
                   said)
            held = broker.assignments()[0]
            expect("the assignment records project, session, workspace and task", held["project"] ==
                   "Synthetic project" and held["session_id"] == result["session"] and held["task"] == f"{ONE}#7",
                   held)
            expect("the dry-run push wrote nothing",
                   "preflight" not in run(bare, "git", "branch", "--list", env=clean).stdout)
            expect("repository authorization was approved apart from the launch",
                   "STEP 1 of 2" in done.stdout and broker.repositories()[ONE]["accounts"] == [account])
            expect("revoked access no longer fetches",
                   run(path, "git", "fetch", "origin", env=dict(clean, GIT_SSL_CAINFO=str(cert),
                                                                  GIT_TERMINAL_PROMPT="0"), check=False).returncode != 0)
        agents = {a["name"]: a["id"] for a in request("GET", "/v1/agents")[1]["data"]}

        def launch(body):
            """Preview and approve over HTTP, as the page does."""
            status, plan = request("POST", "/v1/agentworks/plan", body)
            if status != 200:
                return status, plan
            consent = urllib.request.Request(f"{idp_url}/consent", method="POST",
                                             data=urllib.parse.urlencode({"url": plan["authorize_url"]}).encode())
            with urllib.request.urlopen(consent, timeout=30) as response:
                granted = json.loads(response.read())
            return request("POST", "/v1/agentworks/approve", granted)

        wanted = {"host_id": HOST_ID, "repositories": {ONE: ["read"]}, "primary": ONE, "hours": 1}
        before = len(broker.assignments())
        refused = request("POST", "/v1/agentworks/plan", dict(wanted, agent=agents["synthetic-unusable"],
                                                             harness="openai-agents"))
        expect("an agent the host cannot run is refused before any access, whatever the client claims",
               refused[0] == 409 and "claude-native" in refused[1] and len(broker.assignments()) == before, refused)
        expect("a launch without a checkable agent is refused",
               request("POST", "/v1/agentworks/plan", wanted)[0] == 409)
        expect("the server's session lifecycle is not a browser operation",
               request("POST", "/v1/agentworks/session-ended", {"session_ids": ["conv_anything"]})[0] == 404)

        managed = home / "omnigent-workspaces/managed/direct/One"
        managed.mkdir(parents=True)
        status, made = request("POST", "/v1/sessions", {"agent_id": agents["synthetic-unusable"], "host_id": HOST_ID,
                                                       "workspace": str(managed)})
        expect("a session sent straight to the server cannot start that agent in a managed workspace",
               fake.wait(lambda: "incompatible_host" in (base / "server.log").read_text(), 30)
               or (status >= 400 and "claude-native" in str(made)), (status, str(made)[:600]))

        # A launch whose session never worked and was then deleted in Omnigent, as seen with 0.1.2.
        status, approved = launch(dict(wanted, agent=agents[fake.AGENT]))
        held_id = approved["assignment"]["id"] if status == 200 else None
        checkout = home / f"omnigent-workspaces/managed/{held_id}/One"
        checkout.mkdir(parents=True, exist_ok=True)
        status, made = request("POST", "/v1/sessions", {"agent_id": agents[fake.AGENT], "host_id": HOST_ID,
                                                       "workspace": str(checkout)})
        session = made["id"] if isinstance(made, dict) else None
        bound = request("POST", "/v1/agentworks/bind", {"id": held_id, "bind_token": approved.get("bind_token"),
                                                       "session_id": session})
        broker.process = lambda pid: (str(checkout), {"OMNIGENT_SESSION_ID": session})
        credential = lambda: broker.handle(os.getuid(), 1, {"op": "credential", "args": {}})
        expect("the bound session obtains a credential", bound[0] == 200 and credential()["token"], bound)
        request("POST", f"/v1/sessions/{session}/events", {"type": "stop_session"})
        request("PATCH", f"/v1/sessions/{session}", {"archived": True})
        expect("stopping and archiving keep the lease", broker.assignment(held_id)["state"] == "active")
        status, reply = request("DELETE", f"/v1/sessions/{session}")
        expect("deleting the session in Omnigent revokes its assignment",
               status == 200 and broker.assignment(held_id)["state"] == "revoked", (status, reply))
        try:
            credential()
            denied = False
        except br.Refused:
            denied = True
        expect("the deleted assignment obtains no new broker credential", denied and not broker.tokens)
        expect("the revocation was acknowledged", not list((base / "lifecycle").glob("*.json")))

        event = {"template": "synthetic", "repository": ONE, "issue": 12}
        first = request("POST", "/v1/agentworks/request", event)
        again = request("POST", "/v1/agentworks/request", event)
        expect("a repeated issue event gives one request and grants nothing",
               first[0] == 200 and first == again and first[1]["status"] == "awaiting-approval"
               and not [a for a in broker.assignments() if a["state"] == "active"], (first, again))
        status, approved = launch({"host_id": HOST_ID, "agent": agents[fake.AGENT], "request": first[1]["id"],
                                   "repositories": {ONE: ["develop"]}, "primary": ONE})
        expect("approving the request grants only what the template names",
               status == 200 and approved["assignment"]["repositories"] == {ONE: ["read"]}
               and approved["assignment"]["task"] == f"{ONE}#12", (status, approved))
        expect("the request reports its worker, and cannot be approved twice",
               request("POST", "/v1/agentworks/request-status", {"request": first[1]["id"]})[1]["status"] == "active"
               and launch({"host_id": HOST_ID, "agent": agents[fake.AGENT], "request": first[1]["id"]})[0] == 409)
        if options.isolated:
            log_text = (base / "server.log").read_text()
            expect("isolation was enforcing throughout", "isolation active: mode=enforce" in log_text, log_text[:2000])
    except Exception as exc:  # noqa: BLE001 - report with the logs below
        expect("the run completes", False, repr(exc))
    finally:
        for process in reversed(processes):  # only the processes started above
            try:
                os.killpg(process.pid, 15)
                process.wait(timeout=30)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                process.kill()
    if not checks or not all(checks.values()):
        for name in ("server", "host"):
            found = base / f"{name}.log"
            if found.exists():
                print(f"--- {name} ---\n{found.read_text()[-4000:]}", file=sys.stderr)
    print(json.dumps({"ok": bool(checks) and all(checks.values()), "checks": len(checks)}))
    return 0 if checks and all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
