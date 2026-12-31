#!/usr/bin/env python3
"""Chat agents and scoped recall against a real, throwaway Omnigent 0.24.0 server and host (#368, #208).

Server, host, data and HOME live in a temporary directory on loopback. The model is a local stand-in for an
OpenAI-compatible chat endpoint, all history is synthetic and no provider or account is used. The browser is
not exercised.

    python3 scripts/agentworks_chat_acceptance.py --omnigent /path/to/bin/omnigent --deja /path/to/deja
"""
from __future__ import annotations

import argparse
import http.server
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agentworks_chat as chat  # noqa: E402
import agentworks_omnigent as omni  # noqa: E402
from agentworks_fake_model import wait  # noqa: E402

PORT, MODEL_PORT = 18979, 18980
SEEN: list[dict] = []  # every chat request the model received
REFUSED: list[tuple] = []  # requests to endpoints a chat-only provider does not have


def content(message):
    value = message.get("content")
    if isinstance(value, str):
        return value
    return " ".join(part.get("text", "") for part in value or [] if isinstance(part, dict))


class Model(http.server.BaseHTTPRequestHandler):
    """``CALL name {json}`` in the last message makes it call that tool, then repeat the result."""

    def log_message(self, *args):
        pass

    def send(self, kind, data):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.send("application/json", b'{"object":"list","data":[{"id":"fake-model","object":"model"}]}')

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        if self.path != "/v1/chat/completions":  # like a chat-only provider: no Responses API
            REFUSED.append((self.path, body.get("model")))
            return self.send_error(404)
        SEEN.append(body)
        messages = body.get("messages", [])
        last = messages[-1] if messages else {}
        text, call = "stand-in reply", None
        if last.get("role") == "tool":
            text = "TOOL RESULT: " + content(last)
        elif "CALL " in content(last):
            name, _, arguments = content(last).split("CALL ", 1)[1].partition(" ")
            call = {"index": 0, "id": f"call_{len(SEEN)}", "type": "function",
                    "function": {"name": name, "arguments": arguments or "{}"}}
        base = {"id": "c1", "object": "chat.completion.chunk", "created": int(time.time()), "model": body["model"]}
        delta = {"role": "assistant", "tool_calls": [call]} if call else {"role": "assistant", "content": text}
        reason = "tool_calls" if call else "stop"
        usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        if not body.get("stream"):
            message = dict(delta, content=None if call else text)
            return self.send("application/json", json.dumps(dict(
                base, object="chat.completion", usage=usage,
                choices=[{"index": 0, "message": message, "finish_reason": reason}])).encode())
        chunks = [dict(base, choices=[{"index": 0, "delta": delta, "finish_reason": None}]),
                  dict(base, choices=[{"index": 0, "delta": {}, "finish_reason": reason}], usage=usage)]
        self.send("text/event-stream",
                  ("".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n").encode())


def items(api, session):
    return api.call("GET", f"/sessions/{session}/items", query={"limit": 100, "order": "asc"})["data"]


def replies(api, session):
    return [omni.text_of(i) for i in items(api, session)
            if i.get("type") == "message" and i.get("role") == "assistant"]


def turn(api, session, text, seconds=90):
    before = len(replies(api, session))
    api.call("POST", f"/sessions/{session}/events", {"type": "message", "data": {
        "role": "user", "content": [{"type": "input_text", "text": text}]}})
    wait(lambda: len(replies(api, session)) > before
         and api.call("GET", f"/sessions/{session}")["status"] == "idle", seconds)
    found = replies(api, session)
    return found[-1] if len(found) > before else ""


def tool_names(request):
    return sorted(t["function"]["name"] for t in request.get("tools") or [])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--omnigent", required=True)
    parser.add_argument("--deja", required=True)
    parser.add_argument("--keep", action="store_true", help="keep the temporary directory")
    args = parser.parse_args(argv)
    results, timings = {}, {}

    def expect(name, condition, detail=""):
        results[name] = bool(condition)
        print(f"{'ok  ' if condition else 'FAIL'} {name} {'' if condition else str(detail)[-900:]}", flush=True)

    base = Path(tempfile.mkdtemp(prefix="agentworks-chat-"))
    user = base / "home"
    env = {"PATH": f"{Path(args.omnigent).parent}:/usr/bin:/bin", "HOME": str(user),
           "OMNIGENT_DATA_DIR": str(base / "data"), "OMNIGENT_CONFIG_HOME": str(base / "config")}
    for key in ("HOME", "OMNIGENT_DATA_DIR", "OMNIGENT_CONFIG_HOME"):
        Path(env[key]).mkdir(mode=0o700)
    (base / "scratch").mkdir()
    provider = {"kind": "local", "openai": {"base_url": f"http://127.0.0.1:{MODEL_PORT}/v1",
                                            "api_key": "synthetic", "wire_api": "chat"}}
    (base / "config/config.yaml").write_text(json.dumps({"providers": {"dell": provider}}))

    # A synthetic decision made in another harness, inside and outside the alpha project.
    for project, marker in (("alpha", "Decision ZEBRAFINCH-42: alpha widgets are blue"),
                            ("secret", "Decision OKAPI-7: secret widgets are green")):
        folder = user / f".claude/projects/-work-{project}"
        folder.mkdir(parents=True)
        (folder / f"synthetic-{project}.jsonl").write_text(json.dumps({
            "type": "user", "sessionId": f"synthetic-{project}", "cwd": f"/work/{project}",
            "timestamp": "2026-12-01T10:00:00Z", "message": {"role": "user", "content": marker}}) + "\n")

    rollout = user / ".codex/sessions/2026/12/02"
    rollout.mkdir(parents=True)
    stamp = "2026-12-02T10:00:00Z"
    (rollout / "rollout-2026-12-02T10-00-00-synthetic.jsonl").write_text("".join(json.dumps(line) + "\n" for line in (
        {"timestamp": stamp, "type": "session_meta", "payload": {"id": "synthetic-codex", "cwd": "/work/alpha",
                                                                "timestamp": stamp}},
        {"timestamp": stamp, "type": "response_item", "payload": {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "Decision PANGOLIN-5: alpha tests run nightly"}]}})))

    config = user / "memory.json"
    config.write_text(json.dumps({"server": f"http://127.0.0.1:{PORT}", "native_stores": ["claude", "codex"], "scopes": {
        "alpha": {"omnigent_projects": ["Alpha"], "native_projects": ["work/alpha"]}}}))
    config.chmod(0o600)
    wrapper = base / "agentworks-memory"
    wrapper.write_text("#!/bin/sh\n" + "".join(f"export {k}='{v}'\n" for k, v in {
        "AGENTWORKS_MEMORY_HOME": user, "AGENTWORKS_MEMORY_CONFIG": config,
        "AGENTWORKS_MEMORY_DEJA": Path(args.deja).resolve()}.items())
        + f'exec {sys.executable} {ROOT / "scripts/agentworks_memory.py"} "$@"\n')
    wrapper.chmod(0o755)
    specs, refused = chat.plan(chat.load_catalog(), ["ollama-dell", "gemini"], {"alpha": "private"})
    for spec in specs:
        if "tools" in spec:
            spec["tools"]["memory"]["command"] = str(wrapper)
    chat.render(base / "agents", specs)
    expect("a public-only provider gets no private history agent",
           refused and not (base / "agents/chat-gemini-alpha").exists(), refused)
    env["PYTHONPATH"] = str(ROOT / "docker/omnigent/enforcement")  # as the chat Compose override mounts it
    env["ROOTEDOPS_CHAT_LOCK"] = "1"
    env["OMNIGENT_BUILTIN_AGENT_DIRS"] = ":".join(str(base / "agents" / s["name"]) for s in specs)

    model = http.server.ThreadingHTTPServer(("127.0.0.1", MODEL_PORT), Model)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    api = omni.Api(f"http://127.0.0.1:{PORT}")
    running: list[subprocess.Popen] = []

    def online():
        return [h["host_id"] for h in api.call("GET", "/hosts")["hosts"] if h["status"] == "online"]

    def start():
        commands = (("server", [args.omnigent, "server", "--host", "127.0.0.1", "--port", str(PORT), "--no-open"],
                     lambda: api.call("GET", "/sessions")),
                    ("host", [args.omnigent, "host", "--server", f"http://127.0.0.1:{PORT}", "--no-open",
                              "--non-interactive"], online))
        for name, command, check in commands:
            with open(base / f"{name}.log", "a") as log:
                running.append(subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT))
            if not wait(check):
                raise omni.OmnigentError(f"{name} did not start: {(base / f'{name}.log').read_text()[-1500:]}")
        return online()[0]

    def stop():
        while running:
            process = running.pop()
            process.terminate()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()

    try:
        host = start()
        agents = {a["name"]: a["id"] for a in api.call("GET", "/agents")["data"]}
        expect("the chat agents are registered", {s["name"] for s in specs} <= set(agents), sorted(agents))

        # Synthetic ChatGPT history: import, reimport.
        fixtures = ROOT / "tests/fixtures/omnigent_migration"
        state = base / "migration"
        state.mkdir(mode=0o700)
        (state / "manifest.json").write_text((fixtures / "synthetic_manifest.json").read_text())
        (state / "manifest.json").chmod(0o600)
        imports = [sys.executable, str(ROOT / "scripts/omnigent_chatgpt_migrate.py"), "import",
                   str(fixtures / "synthetic_export"), "--manifest", str(state / "manifest.json"),
                   "--state", str(state / "state.json"), "--staged-dir", str(state / "staged"),
                   "--server", f"http://127.0.0.1:{PORT}", "--apply", "--confirm-import"]

        def count():
            return len(api.call("GET", "/sessions", query={"include_archived": "true", "limit": 100})["data"])

        first = subprocess.run(imports, env=env, capture_output=True, text=True, timeout=300)
        imported = count()
        expect("synthetic ChatGPT conversations import", first.returncode == 0 and imported > 0,
               first.stdout + first.stderr)
        again = subprocess.run(imports, env=env, capture_output=True, text=True, timeout=300)
        expect("a reimport adds nothing", again.returncode == 0 and count() == imported, again.stderr)
        alpha = api.call("POST", "/projects", {"name": "Alpha"})["id"]
        api.call("POST", "/sessions", {"agent_id": agents["chat-ollama-dell"], "project_id": alpha,
                                       "title": "alpha planning", "initial_items": [{"type": "message", "data": {
                                           "role": "user", "content": [{"type": "input_text", "text":
                                           "Decision QUOKKA-3: alpha ships on Friday"}]}}]})

        # A conversation with no repository or worktree.
        session = api.call("POST", "/sessions", {"agent_id": agents["chat-ollama-dell-alpha"], "host_id": host,
                                                 "workspace": str(base / "scratch"), "project_id": alpha})["id"]
        time.sleep(3)
        began = time.monotonic()
        expect("a chat turn is answered", "stand-in reply" in turn(api, session, "hello, remember heron"),
               (base / "host.log").read_text()[-1500:])
        timings["first_turn_seconds"] = round(time.monotonic() - began, 2)
        began = time.monotonic()
        turn(api, session, "a follow-up")
        timings["follow_up_seconds"] = round(time.monotonic() - began, 2)
        expect("the follow-up carries the context", SEEN and "heron" in json.dumps(SEEN[-1]["messages"]))
        offered = tool_names(SEEN[-1])
        print("     tools offered to the model:", offered)
        expect("memory search is offered and no shell, file, browser or spawn tool",
               "memory__context_search" in offered and not [t for t in offered if t.startswith(
                   ("sys_os_", "sys_terminal", "browser_", "sys_session_create", "sys_session_send"))], offered)
        denied = turn(api, session, "CALL sys_session_list {}")
        expect("another registered tool is refused by policy",
               any(word in denied.lower() for word in ("den", "not allowed", "blocked", "polic")), denied)
        found = turn(api, session, 'CALL memory__context_search {"query":"ZEBRAFINCH widgets"}')
        expect("recall finds a Claude Code decision", "ZEBRAFINCH-42" in found, found)
        found = turn(api, session, 'CALL memory__context_search {"query":"PANGOLIN nightly"}')
        expect("recall finds a Codex decision", "PANGOLIN-5" in found, found)
        found = turn(api, session, 'CALL memory__context_search {"query":"QUOKKA ships"}')
        expect("recall finds an Omnigent conversation with its source", "QUOKKA-3" in found
               and "[Omnigent " in found and "project Alpha" in found, found)
        found = turn(api, session, 'CALL memory__context_search {"query":"OKAPI secret widgets green"}')
        expect("recall cannot reach a project outside the scope", found and "OKAPI-7" not in found, found)

        api.call("PATCH", f"/sessions/{session}", {"model_override": "fake-alternative"})
        mark = len(SEEN)
        turn(api, session, "and now on another model")
        print("     models requested after the override:", [r["model"] for r in SEEN[mark:]])
        print("     refused non-chat requests:", sorted(set(REFUSED)))
        expect("the model can be switched", SEEN[-1]["model"] == "fake-alternative", SEEN[-1]["model"])

        # Continue an imported conversation as a new chat.
        archive = next(s for s in api.call("GET", "/sessions", query={"include_archived": "true", "limit": 100})["data"]
                       if (s.get("labels") or {}).get("omnigent.import.source") == "chatgpt")
        carried = next(t for t in (omni.text_of(i) for i in items(api, archive["id"])) if t)
        fork = api.call("POST", f"/sessions/{archive['id']}/fork",
                        {"title": "continued from import", "agent_id": agents["chat-ollama-dell"]})["id"]
        api.call("POST", f"/hosts/{host}/runners", {"session_id": fork, "workspace": str(base / "scratch")})
        time.sleep(3)
        answered = turn(api, fork, "continue from there")
        probe = json.dumps(carried.split("\n")[-1][-60:])[1:-1]
        expect("a new chat continues an imported conversation", answered and probe in json.dumps(SEEN[-1]["messages"]),
               (answered, probe))
        expect("requests are streamed", all(r.get("stream") for r in SEEN), sum(not r.get("stream") for r in SEEN))

        stop()
        host = start()
        time.sleep(3)
        expect("the conversation resumes after a restart", turn(api, session, "still there?")
               and "heron" in json.dumps(SEEN[-1]["messages"]), (base / "host.log").read_text()[-1500:])
        hits = omni.search(api, "heron")
        expect("previous conversations are searchable", any(s["session"] == session for s in hits["sessions"]), hits)

        for override in ("claude-native", "codex", "auto"):
            try:
                api.call("POST", "/sessions", {"agent_id": agents["chat-ollama-dell"], "harness_override": override})
                refusal = ""
            except omni.OmnigentError as exc:
                refusal = str(exc)
            expect(f"a chat agent cannot be moved to harness {override}", "HTTP 400" in refusal, refusal or "accepted")
        timings["sync"] = json.loads((user / ".local/state/agentworks-memory/status.json").read_text())
    except (omni.OmnigentError, KeyError, IndexError, OSError, ValueError) as exc:
        print("     error:", repr(exc)[:1500], flush=True)
        expect("real server run", False, "see the error above")
    finally:
        stop()
        model.shutdown()
    print(json.dumps({"ok": bool(results) and all(results.values()), "checks": len(results), "timings": timings}))
    if args.keep:
        print("kept", base, file=sys.stderr)
    else:
        shutil.rmtree(base, ignore_errors=True)
    return 0 if results and all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
