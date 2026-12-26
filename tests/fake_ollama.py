"""A stand-in Ollama server: listings, and a scripted OpenAI-compatible chat endpoint. It runs no model."""
import http.server
import json
import threading


class FakeOllama:
    def __init__(self, models, cloud_disabled=True, script=None, context=32768):
        """``script(body)`` returns ``("text", str)`` or ``("tool", name, args)`` for one chat request."""
        self.models, self.cloud_disabled, self.requests = dict(models), cloud_disabled, []
        self.script, self.context, self.chats, self.loaded = script, context, [], None
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                owner.requests.append(("GET", self.path))
                body = {"/api/status": {"cloud": {"disabled": owner.cloud_disabled}},
                        "/api/tags": {"models": [{"name": n, "digest": d, "size": 1 << 30}
                                                 for n, d in owner.models.items()]},
                        "/api/ps": {"models": [{"name": owner.loaded, "context_length": owner.context, "size": 1 << 30,
                                                "size_vram": 0}] if owner.loaded else []},
                        "/api/version": {"version": "0.40.25"}}.get(self.path)
                data = json.dumps(body or {}).encode()
                self.send_response(200 if body is not None else 404)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                owner.requests.append(("POST", self.path))
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if self.path == "/api/chat":                                  # a load request with no messages
                    owner.loaded = body.get("model")
                    return self.reply({"done": True})
                if self.path != "/v1/chat/completions" or owner.script is None:
                    return self.send_error(404)
                owner.chats.append(body)
                owner.loaded = body.get("model")
                action = owner.script(body)
                if action[0] == "tool":
                    delta = {"role": "assistant", "tool_calls": [{"index": 0, "id": f"call_{len(owner.chats)}",
                             "type": "function", "function": {"name": action[1], "arguments": json.dumps(action[2])}}]}
                    finish = "tool_calls"
                else:
                    delta, finish = {"role": "assistant", "content": action[1]}, "stop"
                head = {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": body.get("model")}
                chunks = [dict(head, choices=[{"index": 0, "delta": delta, "finish_reason": None}]),
                          dict(head, choices=[{"index": 0, "delta": {}, "finish_reason": finish}],
                               usage={"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110})]
                data = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data.encode())))
                self.end_headers()
                self.wfile.write(data.encode())

            def reply(self, body):
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
