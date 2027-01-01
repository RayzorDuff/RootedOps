#!/usr/bin/env python3
"""A stand-in model and agent for acceptance runs. It never contacts a provider.

``agentworks_fake_model.py PORT LOG`` serves a minimal OpenAI Responses API on 127.0.0.1 and logs each
request, so a test can see what a real Omnigent harness sent. Disposable environments only.
"""
from __future__ import annotations

import http.server
import json
from pathlib import Path
import sys
import time

AGENT = "agentworks-fake"
REPLY = "fake model reply"
SPEC = f"""spec_version: 1
name: {AGENT}
prompt: Reply briefly.
executor:
  type: omnigent
  model: fake-model
  config:
    harness: openai-agents
"""


def write_agent(directory):
    """The agent directory to name in the server's OMNIGENT_BUILTIN_AGENT_DIRS."""
    path = Path(directory) / AGENT
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.yaml").write_text(SPEC)
    return path


def model_environment(port):
    return {"OPENAI_API_KEY": "synthetic", "OPENAI_BASE_URL": f"http://127.0.0.1:{port}/v1"}


def wait(check, seconds=120):
    """The first truthy result of ``check``, or None."""
    for _ in range(seconds):
        try:
            found = check()
        except Exception:  # noqa: BLE001 - the server or host is still starting
            found = None
        if found:
            return found
        time.sleep(1)
    return None


def hosts(api):
    return {h["name"]: h["host_id"] for h in api.call("GET", "/hosts")["hosts"] if h["status"] == "online"}


def start_session(api, host_id, workspace):
    agent = next(a["id"] for a in api.call("GET", "/agents")["data"] if a["name"] == AGENT)
    return api.call("POST", "/sessions", {"agent_id": agent, "host_id": host_id, "workspace": workspace})["id"]


def messages(api, session_id):
    items = api.call("GET", f"/sessions/{session_id}/items", query={"limit": 100, "order": "asc"})["data"]
    return [i for i in items if i.get("type") == "message"]


def turn(api, session_id, text):
    """Send one message and wait for the next reply and an idle session."""
    before = sum(m.get("role") == "assistant" for m in messages(api, session_id))
    time.sleep(3)  # a freshly launched runner
    api.call("POST", f"/sessions/{session_id}/events", {"type": "message", "data": {
        "role": "user", "content": [{"type": "input_text", "text": text}]}})
    return wait(lambda: sum(m.get("role") == "assistant" for m in messages(api, session_id)) > before
                and api.call("GET", f"/sessions/{session_id}")["status"] == "idle")


class Model(http.server.BaseHTTPRequestHandler):
    log = None

    def log_message(self, *args):
        pass

    def note(self, body):
        with open(self.log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"path": self.path, "body": body}) + "\n")

    def reply(self, value):
        data = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply({"object": "list", "data": [{"id": "fake-model", "object": "model"}]})

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        self.note(body)
        part = {"type": "output_text", "text": REPLY, "annotations": []}
        message = {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed", "content": [part]}
        response = {"id": "resp_1", "object": "response", "created_at": int(time.time()), "model": "fake-model",
                    "status": "completed", "output": [message], "parallel_tool_calls": False, "tool_choice": "auto",
                    "tools": [], "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2,
                                           "input_tokens_details": {"cached_tokens": 0},
                                           "output_tokens_details": {"reasoning_tokens": 0}}}
        if not json.loads(body or "{}").get("stream"):
            return self.reply(response)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        where = {"item_id": "msg_1", "output_index": 0, "content_index": 0}
        events = [
            {"type": "response.created", "response": dict(response, status="in_progress", output=[])},
            {"type": "response.output_item.added", "output_index": 0,
             "item": dict(message, status="in_progress", content=[])},
            dict(where, type="response.content_part.added", part=dict(part, text="")),
            dict(where, type="response.output_text.delta", delta=REPLY, logprobs=[]),
            dict(where, type="response.output_text.done", text=REPLY, logprobs=[]),
            dict(where, type="response.content_part.done", part=part),
            {"type": "response.output_item.done", "output_index": 0, "item": message},
            {"type": "response.completed", "response": response}]
        for number, event in enumerate(events):
            event["sequence_number"] = number
            self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
            self.wfile.flush()


def requests(log):
    """Model requests received so far, as raw bodies."""
    path = Path(log)
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [json.loads(line)["body"] for line in lines]


if __name__ == "__main__":
    Model.log = sys.argv[2]
    http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Model).serve_forever()
