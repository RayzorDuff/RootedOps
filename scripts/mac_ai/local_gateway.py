"""Parent-held, inference-only gateway for one verified local Ollama model."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import http.client
import json
import secrets
import socket
import threading
import time
from typing import Callable, Optional

import ollama_handoff
from .schema import ContractError

OLLAMA_HOST = "127.0.0.1"
OLLAMA_PORT = 11434
OLLAMA_PATH = "/v1/chat/completions"
GATEWAY_PATH = "/v1/chat/completions"
MAX_REQUEST_BYTES = 1_000_000
MAX_RESPONSE_BYTES = 4_000_000
MAX_MESSAGES = 512
MAX_ASSIGNMENT_REQUESTS = 100
MAX_ASSIGNMENT_TOKENS = 2_000_000


class GatewayError(ContractError):
    """A safe inference gateway policy or transport failure."""


def _forward_to_ollama(body: bytes, timeout: float, *, port: int = OLLAMA_PORT) -> tuple[int, dict[str, str], bytes]:
    """Send one request to the fixed loopback chat endpoint; never follow redirects."""
    if timeout <= 0:
        raise TimeoutError
    if port not in (OLLAMA_PORT, 11435):
        raise GatewayError("Unapproved Ollama upstream port")
    deadline = time.monotonic() + timeout
    connection = http.client.HTTPConnection(OLLAMA_HOST, port, timeout=timeout)
    try:
        connection.request("POST", OLLAMA_PATH, body=body,
                           headers={"Content-Type": "application/json", "Accept": "application/json"})
        response = connection.getresponse()
        if 300 <= response.status < 400:
            return response.status, {}, b""
        result = bytearray()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            if connection.sock is not None:
                connection.sock.settimeout(remaining)
            part = response.read1(min(65536, MAX_RESPONSE_BYTES + 1 - len(result)))
            if not part:
                break
            result.extend(part)
            if len(result) > MAX_RESPONSE_BYTES:
                return 502, {}, b""
        if time.monotonic() >= deadline:
            raise TimeoutError
        return response.status, {"content-type": response.getheader("Content-Type", "")}, bytes(result)
    finally:
        connection.close()


class LocalInferenceGateway:
    """Expose only one model's chat inference through a private authenticated port."""

    def __init__(self, model: str, digest: str, *, context_tokens: int,
                 max_output_tokens: int, timeout_seconds: float,
                 max_requests: int = MAX_ASSIGNMENT_REQUESTS,
                 max_tokens: int = MAX_ASSIGNMENT_TOKENS,
                 deadline: Optional[float] = None,
                 verify_model: Callable[[str], str] = ollama_handoff.verify_model,
                 forward: Callable[[bytes, float], tuple[int, dict[str, str], bytes]] = _forward_to_ollama,
                 clock: Callable[[], float] = time.monotonic):
        if (not model or not digest or context_tokens < 1 or max_output_tokens < 1 or
                timeout_seconds < 1 or not 1 <= max_requests <= MAX_ASSIGNMENT_REQUESTS or
                not 1 <= max_tokens <= MAX_ASSIGNMENT_TOKENS):
            raise GatewayError("Invalid local inference gateway limits")
        self.model = model
        self.digest = digest
        self.context_tokens = context_tokens
        self.max_output_tokens = max_output_tokens
        self.timeout_seconds = timeout_seconds
        self.max_requests, self.max_tokens = max_requests, max_tokens
        self.requests = self.reserved_tokens = 0
        self.request_bytes = self.response_bytes = 0
        self.observed_prompt_tokens = 0
        self.rejections: dict[str, int] = {}
        self._admission = threading.Lock()
        self._verify_model = verify_model
        self._forward = forward
        self._clock = clock
        self._deadline = min(clock() + timeout_seconds, deadline) if deadline is not None else clock() + timeout_seconds
        self.token = secrets.token_urlsafe(32)
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.base_url: Optional[str] = None
        self.port: Optional[int] = None

    def _verify(self) -> None:
        try:
            actual = self._verify_model(self.model)
        except Exception as exc:
            raise GatewayError("Ollama cloud policy or local model verification failed") from exc
        if actual != self.digest:
            raise GatewayError("Installed local model digest changed")

    def request_counts(self) -> dict[str, int]:
        """Return only sanitized numeric accounting fields for the assignment receipt."""
        return {"gateway_requests": self.requests, "gateway_request_bytes": self.request_bytes,
                "gateway_response_bytes": self.response_bytes,
                "gateway_reserved_tokens": self.reserved_tokens,
                "gateway_observed_prompt_tokens": self.observed_prompt_tokens}

    def dispatch(self, path: str, headers: dict, body: bytes) -> tuple[int, dict[str, str], bytes]:
        """Validate one parent-approved request and return a safe HTTP response."""
        # Hold admission through the upstream result: a second handler cannot spend
        # the same remaining request/token allowance while the first is in flight.
        with self._admission:
            return self._dispatch_serial(path, headers, body)

    def _dispatch_serial(self, path: str, headers: dict, body: bytes) -> tuple[int, dict[str, str], bytes]:
        def reject(status: int, code: str):
            self.rejections[code] = self.rejections.get(code, 0) + 1
            return self._error(status, code)

        self.request_bytes += len(body)
        if path != GATEWAY_PATH:
            return reject(404, "not_found")
        if self._clock() >= self._deadline:
            return reject(504, "deadline_exceeded")
        normalized = {str(key).lower(): str(value) for key, value in headers.items()}
        supplied = normalized.get("authorization", "")
        if not supplied.startswith("Bearer ") or not hmac.compare_digest(supplied[7:], self.token):
            return reject(403, "unauthorized")
        if len(body) > MAX_REQUEST_BYTES:
            return reject(413, "request_too_large")
        if normalized.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            return reject(415, "json_required")
        try:
            request = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            return reject(400, "invalid_json")
        if not isinstance(request, dict) or request.get("model") != self.model:
            return reject(403, "model_not_authorized")
        stream = request.get("stream", False)
        if not isinstance(stream, bool):
            return reject(400, "invalid_stream_flag")
        messages = request.get("messages")
        if not isinstance(messages, list) or not messages or len(messages) > MAX_MESSAGES:
            return reject(400, "messages_invalid")
        if any(not isinstance(message, dict) or message.get("role") not in
               ("system", "user", "assistant", "tool") for message in messages):
            return reject(400, "messages_invalid")
        # Image/audio payloads have model-specific expansion into vision/audio
        # tokens and cannot be accounted for from the JSON request safely.
        for message in messages:
            content = message.get("content")
            if content is not None and not isinstance(content, str):
                if not isinstance(content, list) or any(
                        not isinstance(part, dict) or part.get("type") != "text" or
                        not isinstance(part.get("text"), str) for part in content):
                    return reject(400, "unsupported_content")
        output_value = request.get("max_completion_tokens", request.get("max_tokens", self.max_output_tokens))
        if (isinstance(output_value, bool) or not isinstance(output_value, int) or
                output_value < 1 or output_value > self.max_output_tokens):
            return reject(413, "output_limit_exceeded")
        if self.requests >= self.max_requests:
            return reject(429, "request_budget_exceeded")
        try:
            self._verify()
        except GatewayError:
            return reject(503, "local_model_unavailable")
        remaining = self._deadline - self._clock()
        if remaining <= 0:
            return reject(504, "deadline_exceeded")
        # Buffer one bounded upstream completion and adapt it to SSE for OpenCode.
        # Never let the caller select an upstream path, model or output limit.
        allowed = {"model", "messages", "tools", "tool_choice", "temperature",
                   "top_p", "stop", "seed", "presence_penalty", "frequency_penalty",
                   "parallel_tool_calls", "reasoning_effort"}
        upstream = {key: value for key, value in request.items() if key in allowed}
        upstream["stream"] = False
        # For byte-fallback model tokenizers, one UTF-8 byte cannot expand into
        # more than one token. This is an upper bound, not a bytes/token ratio.
        # Account for the complete serialized prompt, including tools and framing.
        try:
            prompt_bytes = len(json.dumps(upstream, ensure_ascii=False,
                                          separators=(",", ":")).encode("utf-8"))
        except (TypeError, ValueError, UnicodeEncodeError):
            return reject(400, "request_invalid")
        prompt_bound = prompt_bytes
        output_value = min(output_value, self.max_tokens - self.reserved_tokens - prompt_bound)
        output_value = min(output_value, self.context_tokens - prompt_bound)
        if output_value < 1:
            return reject(413, "token_reservation_exceeded")
        # Reserve before sending and never refund: failures can mean the model
        # consumed the request even when the gateway did not receive a response.
        self.requests += 1
        self.reserved_tokens += prompt_bound + output_value
        upstream["max_tokens"] = output_value
        if self.reserved_tokens > self.max_tokens:
            return reject(413, "token_reservation_exceeded")
        try:
            status, response_headers, response_body = self._forward(
                json.dumps(upstream, ensure_ascii=False).encode("utf-8"),
                min(remaining, self.timeout_seconds))
        except (OSError, http.client.HTTPException, TimeoutError):
            return reject(502, "local_inference_unavailable")
        self.response_bytes += len(response_body)
        if self._clock() >= self._deadline:
            return reject(504, "deadline_exceeded")
        if 300 <= status < 400 or not 200 <= status < 300:
            return reject(502, "local_inference_failed")
        if len(response_body) > MAX_RESPONSE_BYTES:
            return reject(502, "response_too_large")
        try:
            result = json.loads(response_body)
        except (ValueError, UnicodeDecodeError):
            return reject(502, "invalid_local_response")
        if not isinstance(result, dict) or result.get("model") != self.model:
            return reject(502, "local_model_mismatch")
        response_type = response_headers.get("content-type", "application/json").split(";", 1)[0].lower()
        if response_type and response_type != "application/json":
            return reject(502, "invalid_local_response")
        usage = result.get("usage")
        if isinstance(usage, dict) and isinstance(usage.get("prompt_tokens"), int):
            self.observed_prompt_tokens += usage["prompt_tokens"]
            if usage["prompt_tokens"] + output_value > self.context_tokens:
                return reject(502, "upstream_context_accounting_invalid")
        if stream:
            try:
                response_body = self._completion_as_sse(result)
            except (KeyError, TypeError, ValueError):
                return reject(502, "invalid_local_completion")
            if len(response_body) > MAX_RESPONSE_BYTES:
                return reject(502, "response_too_large")
            return 200, {"Content-Type": "text/event-stream", "Cache-Control": "no-store"}, response_body
        return 200, {"Content-Type": "application/json", "Cache-Control": "no-store"}, response_body

    @staticmethod
    def _completion_as_sse(result: dict) -> bytes:
        """Convert a complete OpenAI-compatible response to bounded SSE chunks."""
        choices = result["choices"]
        if not isinstance(choices, list) or len(choices) != 1:
            raise ValueError("Expected one completion")
        choice = choices[0]
        message = choice["message"]
        finish_reason = choice["finish_reason"]
        if not isinstance(message, dict) or not isinstance(finish_reason, str) or not finish_reason:
            raise ValueError("Incomplete completion")
        delta = {key: value for key, value in message.items()
                 if key in ("role", "content", "reasoning", "reasoning_content", "refusal", "tool_calls")
                 and value is not None}
        if "tool_calls" in delta:
            calls = delta["tool_calls"]
            if not isinstance(calls, list) or any(not isinstance(call, dict) for call in calls):
                raise ValueError("Invalid tool calls")
            delta["tool_calls"] = [{**call, "index": i} for i, call in enumerate(calls)]
        common = {"id": result.get("id", "chatcmpl-rootedops-local"),
                  "object": "chat.completion.chunk",
                  "created": result.get("created", 0), "model": result["model"]}
        first = {**common, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
        finish = {**common, "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}]}
        if isinstance(result.get("usage"), dict):
            finish["usage"] = result["usage"]
        return ("data: " + json.dumps(first) + "\n\ndata: " + json.dumps(finish)
                + "\n\ndata: [DONE]\n\n").encode("utf-8")

    @staticmethod
    def _error(status: int, code: str) -> tuple[int, dict[str, str], bytes]:
        return status, {"Content-Type": "application/json", "Cache-Control": "no-store"}, json.dumps(
            {"error": {"type": "rootedops_local_gateway", "code": code}}, separators=(",", ":")
        ).encode("utf-8")

    def __enter__(self) -> "LocalInferenceGateway":
        self._verify()
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                return

            def _respond(self, status: int, headers: dict[str, str], payload: bytes) -> None:
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                if payload:
                    self.wfile.write(payload)

            def do_POST(self):
                if self.headers.get("Transfer-Encoding") or self.headers.get("Expect"):
                    self._respond(*gateway._error(400, "unsupported_transport"))
                    return
                try:
                    length = int(self.headers.get("Content-Length", "-1"))
                except ValueError:
                    length = -1
                if length < 0 or length > MAX_REQUEST_BYTES:
                    self._respond(*gateway._error(413 if length > MAX_REQUEST_BYTES else 400,
                                                  "request_too_large" if length > MAX_REQUEST_BYTES else "content_length_required"))
                    return
                self.connection.settimeout(min(gateway.timeout_seconds, 5.0))
                try:
                    body = self.rfile.read(length)
                except (OSError, socket.timeout):
                    self._respond(*gateway._error(408, "request_read_timeout"))
                    return
                if len(body) != length:
                    self._respond(*gateway._error(400, "incomplete_request"))
                    return
                status, headers, payload = gateway.dispatch(self.path, self.headers, body)
                self._respond(status, headers, payload)

            def do_GET(self):
                self._respond(*gateway._error(404, "not_found"))

            def do_DELETE(self):
                self._respond(*gateway._error(404, "not_found"))

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.port = int(self._server.server_address[1])
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        name="rootedops-local-inference-gateway", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2)
        self._server = None
        self._thread = None
