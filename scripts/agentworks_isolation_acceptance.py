#!/usr/bin/env python3
"""Conversation isolation between identities, against a real, throwaway Omnigent 0.24.0 server and hosts (#368).

One operator and three worker identities (standing for the three worker accounts) exist only in a temporary
directory on loopback. All conversations are synthetic and carry a marker that no worker may ever be shown. The
model is a local stand-in; no provider, account, credential or production service is used.

The first phase runs without isolation and with a host signed in as the operator, which reproduces the exposure.
The second enforces isolation over the same data. Every route the server publishes is then tried by each worker
with the operator's identifiers, so a route added by a later release is tried too. The browser and the identity
provider are not exercised: identities are Omnigent's built-in accounts, which share the OIDC session tokens.

    python3 scripts/agentworks_isolation_acceptance.py --omnigent /path/to/bin/omnigent
"""
from __future__ import annotations

import argparse
import http.server
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agentworks_chat as chat  # noqa: E402
import agentworks_chat_acceptance as stand_in  # noqa: E402  (the stand-in model and the synthetic worker agent)
from agentworks_fake_model import wait  # noqa: E402

PORT, MODEL_PORT = 18985, 18986
BASE_URL = f"http://127.0.0.1:{PORT}"
OPERATOR = "operator@example.com"
WORKERS = ("ai-dank@example.com", "ai-rooted@example.com", "ai-edanks@example.com")
MARK = "SYNTHMARKER"  # appears in every operator conversation, title, project, file and comment
PASSWORD = "synthetic-passphrase-1"
# Reads that hand back nothing of another identity's even when they name its session.
HARMLESS = re.compile(r"^/v1/(policy-registry|harnesses|extensions|sandbox-p)")


def request(method, path, token=None, body=None, headers=None, timeout=30, form=None):
    data = form if form is not None else None if body is None else json.dumps(body).encode()
    sent = {"Accept": "application/json", **({"Content-Type": "application/json"} if body is not None else {}),
            **({"Authorization": "Bearer " + token} if token else {}), **(headers or {})}
    call = urllib.request.Request(BASE_URL + path, method=method, data=data, headers=sent)
    try:
        with urllib.request.urlopen(call, timeout=timeout) as response:
            if "text/event-stream" in response.headers.get("Content-Type", ""):
                return response.status, response.read(4096).decode(errors="replace")
            return response.status, response.read().decode(errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(errors="replace")
    except (TimeoutError, OSError) as exc:
        return 0, f"no answer: {exc}"


def ok(method, path, token=None, body=None, **kw):
    status, text = request(method, path, token, body, **kw)
    if not 200 <= status < 300:
        raise RuntimeError(f"{method} {path}: HTTP {status} {text[:400]}")
    return json.loads(text or "{}")


def binding_tokens(world):
    """The tunnel binding tokens of this test's own runner processes, read as any process of that account could."""
    found = set()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            environ = (entry / "environ").read_bytes().split(b"\0")
        except OSError:
            continue
        if any(str(world.base).encode() in item for item in environ):
            found |= {item.split(b"=", 1)[1].decode() for item in environ
                      if item.startswith(b"OMNIGENT_RUNNER_TUNNEL_BINDING_TOKEN=")}
    return found


def mint(world, binding):
    """The runner's own request for an owner token: no login, only the saved binding token."""
    runner = subprocess.run([world.python, "-c", "import sys; from omnigent.runner.identity import "
                             "token_bound_runner_id as i; print(i(sys.argv[1]))", binding],
                            capture_output=True, text=True, check=True).stdout.strip()
    status, text = request("POST", f"/v1/runners/{runner}/token", body={},
                           headers={"X-Omnigent-Runner-Tunnel-Token": binding})
    return status, json.loads(text).get("token") if status == 200 else text


def sessions(token, **query):
    extra = "".join(f"&{k}={v}" for k, v in query.items())
    return ok("GET", "/v1/sessions?limit=100&include_archived=true" + extra, token)["data"]


def login(username):
    found = ok("POST", "/auth/login", body={"username": username, "password": PASSWORD, "issue_refresh": True})
    return {"token": found["token"], "refresh": found.get("refresh_token"), "user": username}


def register(operator, username):
    invite = ok("POST", "/auth/invite", operator, {})["token"]
    ok("POST", "/auth/register", body={"invite": invite, "username": username, "password": PASSWORD})
    return login(username)


def conversation(token, number, project=None):
    made = ok("POST", "/v1/imports", token, {
        "source": "claude", "external_session_id": f"synthetic-{number}", "title": f"{MARK} conversation {number}",
        "items": [{"type": "message", "response_id": "r0", "data": {
            "role": "user", "content": [{"type": "input_text", "text": f"{MARK}-{number} private decision"}]}}]})
    if project:
        ok("PATCH", f"/v1/sessions/{made['session_id']}", token, {"project_id": project})
    return made["session_id"]


def upload(token, session):
    boundary = "synthetic" + secrets.token_hex(8)
    form = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{MARK}.txt"\r\n'
            f"Content-Type: text/plain\r\n\r\n{MARK} attachment\r\n--{boundary}--\r\n").encode()
    status, text = request("POST", f"/v1/sessions/{session}/resources/files", token, form=form,
                           headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    return json.loads(text).get("id") if status < 300 else None


def grants_of(token, session):
    return {g["user_id"]: g["level"] for g in ok("GET", f"/v1/sessions/{session}/permissions", token)["permissions"]}


def snapshot(token, ids):
    """What the operator sees of its own content; no worker request may change it."""
    out = {}
    for session in ids:
        state = ok("GET", f"/v1/sessions/{session}", token)
        items = ok("GET", f"/v1/sessions/{session}/items?limit=100", token)["data"]
        out[session] = [state.get("title"), state.get("archived"), state.get("project_id"), len(items),
                        sorted((u, n) for u, n in grants_of(token, session).items() if u != "__public__")]
    out["projects"] = sorted(p["name"] for p in ok("GET", "/v1/projects", token)["data"])
    return out


def sweep(token, values, routes, markers, mutate):
    """Try every route with another identity's identifiers. Returns (leaks, accepted writes, routes tried)."""
    leaks, accepted, tried = [], [], 0
    for method, template in routes:
        names = re.findall(r"{([^}]+)}", template)
        path = template
        for name in names:
            path = path.replace("{" + name + "}", values.get(name, "none"))
        if method == "get":
            # Streams of other people's sessions must be refused, not held open.
            status, text = request("GET", path, token, timeout=10)
            tried += 1
            found = [m for m in markers if m in text]
            # An echoed identifier in a refusal is not a disclosure; content in any answer is.
            if found and not (status >= 400 and set(found) <= set(values.values())):
                leaks.append(f"GET {template}: HTTP {status} shows {found[0]}")
            elif status == 0 and names:
                leaks.append(f"GET {template}: held open")
        elif mutate and {"session_id", "source_id", "project_id"} & set(names):
            status, text = request(method.upper(), path, token, {}, timeout=20)
            tried += 1
            if 200 <= status < 300 and not HARMLESS.match(template):
                accepted.append(f"{method.upper()} {template}: HTTP {status}")
            if any(m in text for m in markers if m not in values.values()):
                leaks.append(f"{method.upper()} {template}: HTTP {status} shows operator content")
    return leaks, accepted, tried


WEBSOCKET_PROBE = """
import asyncio, json, sys, websockets
async def main(url, token, ids):
    async with websockets.connect(url, additional_headers={"Authorization": "Bearer " + token}) as ws:
        await ws.send(json.dumps({"type": "watch", "session_ids": ids}))
        print(await asyncio.wait_for(ws.recv(), 20))
asyncio.run(main(sys.argv[1], sys.argv[2], sys.argv[3].split(",")))
"""


class World:
    def __init__(self, omnigent: str):
        self.omnigent = omnigent
        self.python = str(Path(omnigent).parent / "python")
        self.base = Path(tempfile.mkdtemp(prefix="agentworks-isolation-")).resolve()
        self.secret = secrets.token_hex(32)
        self.processes: dict[str, subprocess.Popen] = {}
        self.folders = {}
        catalog = chat.load_catalog()
        specs, _ = chat.plan(catalog, ["ollama-dell"], {})
        self.chat_spec, self.catalog = specs, catalog
        for name in ("chat", "work", "server-home", "server-data", "server-config"):
            (self.base / name).mkdir(mode=0o700)
        worker = self.base / "worker-agent" / stand_in.WORKER["name"]
        worker.mkdir(parents=True)
        (worker / "config.yaml").write_text(json.dumps(stand_in.WORKER))
        self.host_ids = {"operator": "host_" + "a" * 32, "worker": "host_" + "b" * 32}
        chat.render(self.base / "agents", specs, catalog, [str(self.base / "chat")],
                    provider_hosts={"ollama-dell": [self.host_ids["operator"]]})
        policy = self.base / "isolation.json"
        policy.write_text(json.dumps({"kind": "rootedops.isolation_policy", "schema_version": 1,
                                      "operators": [OPERATOR], "workers": list(WORKERS)}))
        self.policy = policy
        for name, host_id in self.host_ids.items():
            home = self.base / f"host-{name}"
            for sub in ("", "data", "config"):
                (home / sub).mkdir(mode=0o700)
            provider = {"kind": "local", "openai": {"base_url": f"http://127.0.0.1:{MODEL_PORT}/v1",
                                                    "api_key": "synthetic", "wire_api": "chat", "default": True}}
            (home / "config/config.yaml").write_text(json.dumps(
                {"host": {"host_id": host_id, "name": f"synthetic-{name}"}, "providers": {"dell": provider}}))

    def env(self, name):
        home = self.base / name
        data, config = ((home / "data", home / "config") if name.startswith("host-") else
                        (self.base / "server-data", self.base / "server-config"))
        return {"PATH": f"{Path(self.omnigent).parent}:/usr/bin:/bin", "HOME": str(home),
                "OMNIGENT_DATA_DIR": str(data), "OMNIGENT_CONFIG_HOME": str(config)}

    def spawn(self, name, command, env):
        with open(self.base / f"{name}.log", "a") as log:
            self.processes[name] = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT)

    def server(self, isolation):
        env = dict(self.env("server-home"), **{
            "OMNIGENT_AUTH_ENABLED": "1", "OMNIGENT_AUTH_PROVIDER": "accounts",
            "OMNIGENT_ACCOUNTS_COOKIE_SECRET": self.secret, "OMNIGENT_ACCOUNTS_BASE_URL": BASE_URL,
            "OMNIGENT_ACCOUNTS_INIT_ADMIN_USERNAME": OPERATOR, "OMNIGENT_ACCOUNTS_INIT_ADMIN_PASSWORD": PASSWORD,
            "OMNIGENT_ACCOUNTS_AUTO_OPEN": "0", "PYTHONPATH": str(ROOT / "docker/omnigent/enforcement"),
            "ROOTEDOPS_CHAT_LOCK": "1", "ROOTEDOPS_CHAT_MANIFEST": str(self.base / "agents/chat-manifest.json"),
            "ROOTEDOPS_ISOLATION": isolation, "ROOTEDOPS_ISOLATION_POLICY": str(self.policy),
            "OMNIGENT_BUILTIN_AGENT_DIRS": ":".join(
                [str(self.base / "agents" / s["name"]) for s in self.chat_spec]
                + [str(self.base / "worker-agent" / stand_in.WORKER["name"])])})
        self.spawn("server", [self.omnigent, "server", "--host", "127.0.0.1", "--port", str(PORT), "--no-open"], env)
        if not wait(lambda: request("GET", "/health", timeout=5)[0] == 200, 120):
            raise RuntimeError("server did not start: " + (self.base / "server.log").read_text()[-2000:])

    def host(self, name, identity):
        """A host daemon signed in as ``identity``, as ``omnigent login`` would leave it."""
        env = self.env(f"host-{name}")
        subprocess.run([self.python, "-c", "import sys, time; from omnigent.cli_auth import store_token;"
                        "store_token(sys.argv[1], sys.argv[2], sys.argv[3], time.time() + 3600, sys.argv[4])",
                        BASE_URL, identity["token"], identity["user"], identity["refresh"]], env=env, check=True)
        # The host forks runners from a zygote by default, which hides their environment from /proc. Turned off
        # (a supported setting) so that the test can hold a real binding token, however one might be obtained.
        env["OMNIGENT_RUNNER_ZYGOTE"] = "0"
        self.spawn(f"host-{name}", [self.omnigent, "host", "--server", BASE_URL, "--no-open", "--non-interactive"], env)
        if not wait(lambda: any(h["host_id"].endswith(self.host_ids[name][5:]) and h["status"] == "online"
                                for h in ok("GET", "/v1/hosts", identity["token"])["hosts"]), 120):
            raise RuntimeError(f"host {name} did not start: " + (self.base / f"host-{name}.log").read_text()[-2000:])

    def stop(self, *names):
        for name in names or tuple(self.processes):
            process = self.processes.pop(name, None)
            if process:
                process.terminate()
                try:
                    process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    process.kill()

    def agent_id(self, token, name):
        return next(a["id"] for a in ok("GET", "/v1/agents?limit=100", token)["data"] if a["name"] == name)


def replies(token, session):
    found = ok("GET", f"/v1/sessions/{session}/items?limit=100&order=asc", token)["data"]
    return [" ".join(p.get("text", "") for p in i.get("content", []) if isinstance(p, dict))
            for i in found if i.get("type") == "message" and i.get("role") == "assistant"]


def say(token, session, text, seconds=60):
    """The assistant's answer to one message, or the refusal."""
    before = len(replies(token, session))
    status, refused = request("POST", f"/v1/sessions/{session}/events", token, {"type": "message", "data": {
        "role": "user", "content": [{"type": "input_text", "text": text}]}})
    if status >= 300:
        return f"REFUSED {status}: {refused[:300]}"
    wait(lambda: len(replies(token, session)) > before
         and ok("GET", f"/v1/sessions/{session}", token)["status"] in ("idle", "failed"), seconds)
    found = replies(token, session)
    return found[-1] if len(found) > before else ""


def new_session(world, token, agent, host, folder, title):
    status, text = request("POST", "/v1/sessions", token, {
        "agent_id": world.agent_id(token, agent), "host_id": world.host_ids[host],
        "workspace": str(world.base / folder), "title": title}, timeout=120)
    if status >= 300:
        return status, text
    session = json.loads(text)["id"]
    time.sleep(3)
    return status, session


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--omnigent", required=True, help="the omnigent 0.24.0 command")
    parser.add_argument("--keep", action="store_true", help="keep the temporary directory")
    args = parser.parse_args(argv)
    results = {}

    def expect(name, condition, detail=""):
        results[name] = bool(condition)
        print(f"{'ok  ' if condition else 'FAIL'} {name} {'' if condition else str(detail)[-900:]}", flush=True)

    world = World(args.omnigent)
    model = http.server.ThreadingHTTPServer(("127.0.0.1", MODEL_PORT), stand_in.Model)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    try:
        scenario(world, expect)
    except Exception as exc:  # noqa: BLE001 - report the failure with the logs
        import traceback

        traceback.print_exc()
        expect("the scenario ran to the end", False, exc)
    finally:
        world.stop()
        model.shutdown()
    if not all(results.values()):
        print((world.base / "server.log").read_text()[-4000:], file=sys.stderr)
    if not args.keep:
        import shutil

        shutil.rmtree(world.base, ignore_errors=True)
    print(json.dumps({"ok": bool(results) and all(results.values()), "checks": len(results),
                      "failed": sorted(k for k, v in results.items() if not v)}))
    return 0 if results and all(results.values()) else 1


def scenario(world, expect):
    worker_agent = stand_in.WORKER["name"]

    # --- Phase 1: no isolation, a worker host signed in as the operator (the installation as found) ---
    world.server("off")
    operator = login(OPERATOR)
    workers = [register(operator["token"], name) for name in WORKERS]
    project = ok("POST", "/v1/projects", operator["token"], {"name": f"{MARK} project"})["id"]
    private = conversation(operator["token"], 1, project)
    published = conversation(operator["token"], 2)
    assigned = conversation(operator["token"], 3)
    attachment = upload(operator["token"], private)
    expect("the synthetic attachment was stored", attachment)
    ok("POST", f"/v1/sessions/{private}/comments", operator["token"], {
        "path": "a.txt", "body": f"{MARK} comment", "start_index": 0, "end_index": 1})
    ok("PUT", f"/v1/sessions/{published}/permissions", operator["token"], {"user_id": "__public__", "level": 1})
    expect("without isolation an old public grant is readable by any identity",
           MARK in request("GET", f"/v1/sessions/{published}/items", workers[1]["token"])[1])
    world.host("worker", operator)  # the exposure: a worker account holding the operator's login
    status, before = new_session(world, operator["token"], worker_agent, "worker", "work", "earlier development")
    expect("without isolation a development session runs under the operator", status < 300, before)
    seen = say(operator["token"], before, f'CALL sys_session_get_history {{"conversation_id": "{private}"}}')
    expect("REPRODUCED: that worker reads an unrelated conversation with its own session tool", MARK + "-1" in seen,
           seen)
    saved = binding_tokens(world)
    held = [(binding, answer) for binding in saved for status, answer in [mint(world, binding)] if status == 200]
    expect("REPRODUCED: a saved runner binding token yields an operator token",
           held and private in {s["id"] for s in sessions(held[0][1])}, (len(saved), held and "token"))
    world.stop()

    # --- Phase 2: isolation enforced over the same data ---
    world.secret = secrets.token_hex(32)
    world.server("enforce")
    operator = login(OPERATOR)
    workers = [login(name) for name in WORKERS]
    status, answer = mint(world, held[0][0])
    expect("the saved binding token is worthless after activation, whatever the cookie secret", status == 403,
           (status, answer if status != 200 else "token issued"))
    ids = [private, published, assigned]
    state = snapshot(operator["token"], ids)
    markers = [MARK, private, assigned, published, project]
    openapi = ok("GET", "/openapi.json")
    routes = [(method, path) for path, ops in openapi["paths"].items() for method in ops
              if path.startswith("/v1/") and method in ("get", "post", "put", "patch", "delete")]
    values = {"session_id": private, "source_id": private, "project_id": project, "file_id": attachment,
              "environment_id": "default", "target_user_id": OPERATOR, "user_id": OPERATOR,
              "host_id": world.host_ids["operator"]}
    for worker in workers:
        name, token = worker["user"].split("@")[0], worker["token"]
        expect(f"{name}: lists no operator session", not sessions(token), sessions(token))
        expect(f"{name}: search finds nothing", not sessions(token, search_query=MARK))
        expect(f"{name}: sees no operator project",
               not ok("GET", "/v1/projects", token)["data"] and not ok("GET", "/v1/sessions/projects", token))
        direct = [request("GET", f"/v1/sessions/{session}{suffix}", token)[0]
                  for session in ids for suffix in ("", "/items", "/resources/files", "/comments", "/export",
                                                    f"/resources/files/{attachment}/content")]
        expect(f"{name}: direct reads, attachments and old public grants are refused",
               all(s in (401, 403, 404) for s in direct), direct)
        for target in (private, published):
            leaks, accepted, tried = sweep(token, dict(values, session_id=target, source_id=target), routes,
                                           markers, mutate=target == private)
            expect(f"{name}: {tried} published routes show nothing of {'a private' if target == private else 'a once-public'} conversation",
                   tried > 60 and not leaks, leaks[:8])
            if target == private:
                expect(f"{name}: no write to operator content is accepted", not accepted, accepted[:8])
        probe = subprocess.run([world.python, "-c", WEBSOCKET_PROBE, BASE_URL.replace("http", "ws")
                                + "/v1/sessions/updates", token, ",".join(ids)], capture_output=True, text=True,
                               timeout=60)
        expect(f"{name}: the update stream omits operator sessions",
               probe.returncode == 0 and '"snapshot"' in probe.stdout and MARK not in probe.stdout,
               probe.stdout + probe.stderr)
        fork = request("POST", f"/v1/sessions/{private}/fork", token, {})
        taken = request("POST", "/v1/imports", token, {"source": "claude", "external_session_id": "synthetic-1",
                                                       "title": "x", "items": []})
        expect(f"{name}: cannot fork or take over an operator conversation",
               fork[0] >= 400 and MARK not in fork[1] + taken[1], (fork, taken))
    expect("operator content is unchanged after every worker request", snapshot(operator["token"], ids) == state,
           (state, snapshot(operator["token"], ids)))
    expect("the operator still lists, searches and reads everything",
           set(ids) <= {s["id"] for s in sessions(operator["token"])}
           and private in {s["id"] for s in sessions(operator["token"], search_query=f"{MARK}-1")}
           and MARK + "-1" in request("GET", f"/v1/sessions/{private}/items", operator["token"])[1])
    public = request("PUT", f"/v1/sessions/{private}/permissions", operator["token"],
                     {"user_id": "__public__", "level": 1})
    expect("a new public grant is refused", public[0] == 403 and "isolation" in public[1], public)

    # Assignment scope: the operator shares one conversation with one worker, and can take it back.
    dank, rooted = workers[0], workers[1]
    ok("PUT", f"/v1/sessions/{assigned}/permissions", operator["token"], {"user_id": dank["user"], "level": 1})
    expect("a shared conversation is the only one that worker can read",
           {s["id"] for s in sessions(dank["token"])} == {assigned}
           and request("GET", f"/v1/sessions/{private}/items", dank["token"])[0] == 404)
    expect("no other worker can read it", request("GET", f"/v1/sessions/{assigned}/items", rooted["token"])[0] == 404)
    onward = request("PUT", f"/v1/sessions/{assigned}/permissions", dank["token"],
                     {"user_id": rooted["user"], "level": 1})
    expect("a worker cannot pass access on", onward[0] == 403, onward)
    ok("DELETE", f"/v1/sessions/{assigned}/permissions/{dank['user']}", operator["token"])
    expect("revoking the share removes access",
           request("GET", f"/v1/sessions/{assigned}/items", dank["token"])[0] == 404 and not sessions(dank["token"]))

    # Chat belongs on the operator's chat host; development belongs on a worker's own host.
    world.host("operator", operator)
    status, answer = new_session(world, operator["token"], "chat-ollama-dell", "operator", "chat", "operator chat")
    expect("the operator starts a chat on the chat host", status < 300, answer)
    operator_chat = answer
    expect("the chat answers without a repository",
           "stand-in reply" in say(operator["token"], operator_chat, f"{MARK}-chat remember heron"))
    status, text = new_session(world, operator["token"], worker_agent, "operator", "work", "dev on operator host")
    expect("an agent with tools is refused on the operator's host before a session exists", status == 409, (status, text))
    world.host("worker", operator)
    refused = say(operator["token"], before, "continue the earlier development")
    expect("a session left from before cannot run on after isolation is enforced",
           refused.startswith("REFUSED") or "stand-in reply" not in refused, refused)
    world.stop("host-worker")

    # The same host, now signed in with its own identity. Upstream refuses another owner's host ID, so it is new.
    world.host_ids["worker"] = "host_" + "d" * 32
    config = world.base / "host-worker/config/config.yaml"
    data = json.loads(config.read_text())
    data["host"] = {"host_id": world.host_ids["worker"], "name": "synthetic-worker-own"}
    config.write_text(json.dumps(data))
    world.host("worker", dank)
    status, text = new_session(world, operator["token"], "chat-ollama-dell", "worker", "chat", "wrong host")
    expect("a chat on a host not prepared for its provider is refused before a session exists",
           status in (403, 409), (status, text))
    status, text = new_session(world, operator["token"], worker_agent, "worker", "work", "operator on worker host")
    expect("the operator cannot launch on a worker's host", status >= 400, (status, text))
    status, work = new_session(world, dank["token"], worker_agent, "worker", "work", "synthetic assignment")
    expect("a worker identity launches a development session on its own host", status < 300, work)
    expect("it answers", "stand-in reply" in say(dank["token"], work, "start the assignment"),
           (world.base / "host-worker.log").read_text()[-1500:])
    grants = grants_of(operator["token"], work)
    expect("the operator is given manage access to it", grants.get(OPERATOR) == 3 and grants.get(dank["user"]) == 4,
           grants)
    expect("the operator lists, searches and continues it",
           work in {s["id"] for s in sessions(operator["token"])}
           and work in {s["id"] for s in sessions(operator["token"], search_query="assignment")}
           and "stand-in reply" in say(operator["token"], work, "operator follow-up"))
    for tool, arguments in (("sys_session_list", "{}"),
                            ("sys_session_get_history", json.dumps({"conversation_id": private})),
                            ("sys_session_get_history", json.dumps({"conversation_id": operator_chat}))):
        seen = say(dank["token"], work, f"CALL {tool} {arguments}")
        expect(f"the running worker's own {tool} shows nothing of the operator's",
               seen.startswith("TOOL RESULT") and MARK + "-" not in seen, seen)

    # Renewal, reconnection and restart.
    renewed = ok_refresh(dank["refresh"])
    expect("a renewed worker credential has the same scope",
           renewed[0] == 200 and {s["id"] for s in sessions(renewed[1]["access_token"])} == {work}
           and request("GET", f"/v1/sessions/{private}/items", renewed[1]["access_token"])[0] == 404, renewed[0])
    world.stop()
    world.server("enforce")
    expect("the scope holds after a server restart",
           request("GET", f"/v1/sessions/{private}/items", dank["token"])[0] == 404
           and {s["id"] for s in sessions(dank["token"])} == {work})
    world.host("worker", login(dank["user"]))
    expect("a resumed session keeps the worker's scope",
           MARK + "-1" not in say(dank["token"], work, f'CALL sys_session_get_history {{"conversation_id": "{private}"}}'))

    # A copied credential of the operator dies with the signing secret.
    copied = login(OPERATOR)
    world.stop()
    world.secret = secrets.token_hex(32)
    world.server("enforce")
    expect("rotating the cookie secret ends a copied operator session", sessions_status(copied["token"]) == 401)
    expect("and its refresh grant", ok_refresh(copied["refresh"])[0] >= 400)
    fresh = login(OPERATOR)
    expect("the operator signs in again and everything is still there",
           set(ids) | {work, operator_chat} <= {s["id"] for s in sessions(fresh["token"])})

    # A worker identity that was made an administrator would see everything, so it is refused everything.
    world.stop()
    subprocess.run([world.python, "-c", "import sys, sqlite3; db = sqlite3.connect(sys.argv[1]);"
                    "db.execute('update users set is_admin = 1 where id = ?', (sys.argv[2],)); db.commit()",
                    str(world.base / "server-data/chat.db"), rooted["user"]], check=True)
    world.server("enforce")
    rooted = login(rooted["user"])
    answers = [request("GET", path, rooted["token"]) for path in
               ("/v1/sessions", f"/v1/sessions/{private}/items", "/v1/projects")]
    expect("a worker identity that is an administrator is refused",
           all(status == 403 and MARK not in text for status, text in answers), answers)


def sessions_status(token):
    return request("GET", "/v1/sessions", token)[0]


def ok_refresh(refresh_token):
    form = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": refresh_token,
                                   "client_id": "omnigent-cli"}).encode()
    status, text = request("POST", "/oauth/token", form=form,
                           headers={"Content-Type": "application/x-www-form-urlencoded"})
    return status, json.loads(text) if status == 200 else text


if __name__ == "__main__":
    sys.exit(main())
