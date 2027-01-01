#!/usr/bin/env python3
"""What does a harness's own shell tool see in a managed session? (#317)

Runs the installed harness binary once against a fake model on this machine
that asks it to run one shell command, then reports the environment that
command had. The home directory is temporary and empty, no credential is used
and other network traffic is sent to a closed port. Run it with the Omnigent
virtualenv's Python so the harness gets the environment Omnigent would give it.

This is not a session qualification: it does not exercise Omnigent's own
launch of the harness, the broker or GitHub.
"""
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

HERE = Path(__file__).resolve().parent
HARNESSES = ("claude", "codex", "opencode", "agy")
SHELL_TOOLS = ("bash", "exec_command", "shell_command", "shell", "run_command")
DONE = "ROOTEDOPS-PROBE-DONE"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, HERE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def find_tools(node):
    """Tool declarations in any of the four wire formats."""
    if isinstance(node, dict):
        schema = node.get("input_schema") or node.get("parameters") or node.get("parametersJsonSchema")
        if isinstance(node.get("name"), str) and isinstance(schema, dict):
            yield node["name"], schema
        for value in node.values():
            yield from find_tools(value)
    elif isinstance(node, list):
        for value in node:
            yield from find_tools(value)


def arguments(schema, command, cwd):
    out = {}
    properties = schema.get("properties") or {}
    for key, prop in properties.items():
        kind = str(prop.get("type", "string")).lower()
        lower = key.lower()
        if lower in ("command", "cmd", "commandline", "command_line"):
            out[key] = ["bash", "-lc", command] if kind == "array" else command
        elif lower in ("cwd", "workdir", "working_directory"):
            out[key] = cwd
        elif key in (schema.get("required") or []):
            out[key] = {"integer": 10000, "number": 10000, "boolean": False, "array": [], "object": {}}.get(
                kind, "probe")
    return out


class Model(http.server.BaseHTTPRequestHandler):
    """Asks for the probe command once, then ends the turn."""

    def log_message(self, *args):
        pass

    def send(self, body, kind="text/event-stream", status=200):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.send(json.dumps({"data": [{"id": "probe-model"}], "models": []}), "application/json")

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            request = json.loads(raw)
        except ValueError:
            self.send("{}", "application/json", 400)
            return
        self.server.paths.append(self.path)
        finished = DONE.encode() in raw
        call = None
        if not finished and not self.server.asked:
            for name, schema in find_tools(request):
                if name.lower() in SHELL_TOOLS:
                    call = (name, arguments(schema, self.server.command, self.server.cwd))
                    self.server.asked = name
                    break
        if "count_tokens" in self.path:
            self.send('{"input_tokens": 1}', "application/json")
        elif "/messages" in self.path:
            self.anthropic(call)
        elif self.path.endswith("/responses"):
            self.openai_responses(call)
        elif "/chat/completions" in self.path:
            self.chat(call)
        elif "enerateContent" in self.path:
            self.gemini(call, "stream" in self.path)
        else:
            self.send("{}", "application/json")

    def events(self, items):
        self.send("".join(f"event: {d.get('type', 'message')}\ndata: {json.dumps(d)}\n\n" for d in items))

    def anthropic(self, call):
        start = {"type": "message_start", "message": {
            "id": "msg_1", "type": "message", "role": "assistant", "model": "probe-model", "content": [],
            "stop_reason": None, "usage": {"input_tokens": 1, "output_tokens": 1}}}
        if call:
            block = {"type": "tool_use", "id": "toolu_1", "name": call[0], "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(call[1])}
        else:
            block, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": "done"}
        self.events([start, {"type": "content_block_start", "index": 0, "content_block": block},
                     {"type": "content_block_delta", "index": 0, "delta": delta},
                     {"type": "content_block_stop", "index": 0},
                     {"type": "message_delta", "delta": {"stop_reason": "tool_use" if call else "end_turn"},
                      "usage": {"output_tokens": 1}}, {"type": "message_stop"}])

    def openai_responses(self, call):
        item = ({"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": call[0],
                 "arguments": json.dumps(call[1])} if call else
                {"type": "message", "id": "m_1", "role": "assistant",
                 "content": [{"type": "output_text", "text": "done"}]})
        response = {"id": "resp_1", "object": "response", "output": [item], "status": "completed",
                    "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}
        self.events([{"type": "response.created", "response": {"id": "resp_1"}},
                     {"type": "response.output_item.done", "output_index": 0, "item": item},
                     {"type": "response.completed", "response": response}])

    def chat(self, call):
        delta = {"role": "assistant", "content": "done"}
        if call:
            delta = {"role": "assistant", "tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                     "function": {"name": call[0], "arguments": json.dumps(call[1])}}]}
        chunk = {"id": "c1", "object": "chat.completion.chunk", "created": 0, "model": "probe-model"}
        first = dict(chunk, choices=[{"index": 0, "delta": delta, "finish_reason": None}])
        last = dict(chunk, choices=[{"index": 0, "delta": {}, "finish_reason": "tool_calls" if call else "stop"}],
                    usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})
        self.send(f"data: {json.dumps(first)}\n\ndata: {json.dumps(last)}\n\ndata: [DONE]\n\n")

    def gemini(self, call, stream):
        part = {"functionCall": {"name": call[0], "args": call[1]}} if call else {"text": "done"}
        reply = {"candidates": [{"content": {"role": "model", "parts": [part]}, "finishReason": "STOP",
                                 "index": 0}],
                 "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1, "totalTokenCount": 2}}
        if stream:
            self.send(f"data: {json.dumps(reply)}\n\n")
        else:
            self.send(json.dumps(reply), "application/json")


def command_for(harness, binary, url, home, env):
    """Point one harness at the fake model, using only files in the temporary home."""
    if harness == "claude":
        env.update(ANTHROPIC_BASE_URL=url, ANTHROPIC_API_KEY="probe", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
        return [binary, "-p", "run the probe", "--dangerously-skip-permissions"]
    if harness == "codex":
        env["PROBE_KEY"] = "probe"
        provider = f'{{name="probe",base_url="{url}/v1",wire_api="responses",env_key="PROBE_KEY"}}'
        return [binary, "-c", f"model_providers.probe={provider}", "-c", 'model_provider="probe"', "-m",
                "probe-model", "exec", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox",
                "run the probe"]
    if harness == "opencode":
        config = Path(env.get("XDG_CONFIG_HOME") or home / ".config") / "opencode"
        config.mkdir(parents=True, exist_ok=True)
        (config / "opencode.json").write_text(json.dumps({
            "$schema": "https://opencode.ai/config.json", "model": "probe/probe-model",
            "providers": {"probe": {"name": "probe", "package": "aisdk:@ai-sdk/openai-compatible",
                                    "settings": {"baseURL": url + "/v1", "apiKey": "probe"},
                                    "models": {"probe-model": {"name": "probe-model"}}}},
            "provider": {"probe": {"npm": "@ai-sdk/openai-compatible",
                                   "options": {"baseURL": url + "/v1", "apiKey": "probe"},
                                   "models": {"probe-model": {"name": "probe-model"}}}}}))
        return [binary, "run", "--standalone", "--auto", "-m", "probe/probe-model", "run the probe"]
    env.update(GEMINI_API_KEY="probe", GOOGLE_GEMINI_BASE_URL=url)
    return [binary, "--print", "run the probe", "--dangerously-skip-permissions", "--print-timeout", "60s"]


def omnigent_filter(harness, env, home):
    """Omnigent 0.24.0's own environment builder for this harness."""
    saved = dict(os.environ)
    os.environ.clear()
    os.environ.update(env)
    try:
        if harness == "codex":
            from omnigent.inner.codex_executor import _clean_codex_env
            return _clean_codex_env()
        if harness == "opencode":
            from omnigent.harnesses.opencode_native.app_server import filtered_server_env
            return filtered_server_env(bridge_dir=home / "bridge", auth_secret="probe")
        from omnigent.inner.terminal import terminal_pane_environment
        return terminal_pane_environment(inherit_env=True, env={}, env_unset=[])
    finally:
        os.environ.clear()
        os.environ.update(saved)


def probe(harness, binary, timeout=75):
    client, host = _load("omnigent_github_client"), _load("omnigent_github_host")
    with tempfile.TemporaryDirectory(prefix="rootedops-probe-", ignore_cleanup_errors=True) as temporary:
        home = Path(temporary).resolve()
        workspace = home / "omnigent-workspaces/managed/probe"
        workspace.mkdir(parents=True)
        shims = home / "shims"
        shims.mkdir()
        (shims / "gh").write_text("#!/bin/sh\necho probe-shim\n")
        (shims / "gh").chmod(0o755)
        client.SHIMS, client.HELPER = str(shims), str(home / "git-credential-rootedops")
        # Login shells on the workers prepend ~/.local/bin; reproduce that.
        (home / ".profile").write_text('PATH="$HOME/.local/bin:$PATH"\n')
        result = home / "result.txt"
        script = home / "probe.sh"
        script.write_text(
            "{\n"
            + "".join(f'echo "{k}=${{{k}-<unset>}}"\n' for k in (*client.MANAGED_KEYS, "SSH_AUTH_SOCK",
                                                                  "GH_TOKEN", "GITHUB_TOKEN", "GIT_TOKEN"))
            + 'echo "gh=$(command -v gh)"\necho "helpers=$(git config --get-all credential.helper | tail -1)"\n'
            + f"}} > '{result}'\necho {DONE}\n")
        base = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8", "TERM": "dumb",
                "SHELL": "/bin/bash", "SSH_AUTH_SOCK": str(home / "agent"), "GH_TOKEN": "probe-personal",
                "GITHUB_TOKEN": "probe-personal", "GIT_TOKEN": "probe-personal"}
        env = omnigent_filter(harness, host.runner_environment(client, base, str(workspace)), home)
        dead = "http://127.0.0.1:9"
        env.update(HTTPS_PROXY=dead, HTTP_PROXY=dead, https_proxy=dead, http_proxy=dead,
                   NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model)
        server.paths, server.asked, server.cwd = [], None, str(workspace)
        server.command = f"sh '{script}'"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            argv = command_for(harness, binary, url, home, env)
            try:
                run = subprocess.run(argv, cwd=workspace, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                     text=True, timeout=timeout, check=False, start_new_session=True)
                tail = (run.stdout + run.stderr)[-1500:]
                code = run.returncode
            except subprocess.TimeoutExpired as exc:
                tail, code = str(exc), "timeout"
        finally:
            server.shutdown()
            server.server_close()
        report = {"harness": harness, "exit": code, "shell_tool": server.asked, "requests": server.paths[:6]}
        if not result.is_file():
            return dict(report, verdict="not_demonstrated", output=tail)
        seen = dict(line.split("=", 1) for line in result.read_text().splitlines() if "=" in line)
        kept = (seen.get(client.MANAGED_ENV) == "1" and seen.get(client.WORKSPACE_ENV) == str(workspace)
                and seen.get("GIT_SSH_COMMAND") == "/bin/false" and seen.get("GH_CONFIG_DIR", "").startswith(str(home))
                and seen.get("helpers") == client.HELPER)
        clean = all(seen.get(k) == "<unset>" for k in ("SSH_AUTH_SOCK", "GH_TOKEN", "GITHUB_TOKEN", "GIT_TOKEN"))
        shim = seen.get("gh") == str(shims / "gh")
        return dict(report, managed_environment=kept, no_inherited_credentials=clean, shim_first_on_path=shim,
                    verdict="pass" if kept and clean and shim else "fail",
                    environment={k: v.replace(str(home), "~") for k, v in seen.items()})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("harness", nargs="+", choices=HARNESSES)
    parser.add_argument("--binary", action="append", default=[], metavar="HARNESS=PATH")
    args = parser.parse_args(argv)
    binaries = dict(b.split("=", 1) for b in args.binary)
    failed = False
    for harness in args.harness:
        binary = binaries.get(harness) or shutil.which(harness)
        if not binary:
            print(json.dumps({"harness": harness, "verdict": "not_installed"}))
            continue
        report = probe(harness, binary)
        failed |= report["verdict"] != "pass"
        print(json.dumps(report, indent=2))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
