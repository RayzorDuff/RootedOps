"""Bounded ACP v1 client primitives for the native Antigravity candidate.

ACP request permissions are treated as untrusted requests. No permission is
granted unless a caller supplies a supervised, per-operation approval callback.
This protocol client is not an operating-system sandbox.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import base64
import json
import os
import selectors
import signal
import subprocess
import time
from typing import Any, Callable, Mapping, Optional, Sequence

MAX_FRAME_BYTES = 2_000_000
MAX_EVENTS = 20_000
MAX_TEXT_BYTES = 2_000_000
MAX_USAGE_TOKENS = 2_000_000


class ACPError(RuntimeError):
    """Malformed, unauthorized, or failed ACP exchange."""


class ACPTransport:
    """Newline-delimited JSON-RPC process transport with bounded reads."""

    def __init__(self, process: subprocess.Popen[bytes]):
        if process.stdin is None or process.stdout is None:
            raise ACPError("ACP process requires piped stdin and stdout")
        self.process = process
        self._buffer = bytearray()
        self._selector = selectors.DefaultSelector()
        os.set_blocking(process.stdout.fileno(), False)
        self._selector.register(process.stdout, selectors.EVENT_READ)

    def send(self, message: Mapping[str, Any]) -> None:
        if self.process.poll() is not None:
            raise ACPError("ACP process exited before request delivery")
        data = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"
        if len(data) > MAX_FRAME_BYTES:
            raise ACPError("ACP request exceeds frame limit")
        self.process.stdin.write(data)
        self.process.stdin.flush()

    def receive(self, deadline: float) -> dict[str, Any]:
        while True:
            newline = self._buffer.find(b"\n")
            if newline >= 0:
                line = bytes(self._buffer[:newline])
                del self._buffer[:newline + 1]
                if not line or len(line) > MAX_FRAME_BYTES:
                    raise ACPError("ACP response frame is empty or oversized")
                try:
                    message = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as exc:
                    raise ACPError("ACP emitted invalid UTF-8 JSON-RPC") from exc
                if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                    raise ACPError("ACP emitted an invalid JSON-RPC envelope")
                return message
            if len(self._buffer) > MAX_FRAME_BYTES:
                raise ACPError("ACP response frame exceeds limit")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("ACP response deadline expired")
            ready = self._selector.select(min(remaining, 0.25))
            if not ready:
                if self.process.poll() is not None:
                    raise ACPError("ACP process exited before completing the response")
                continue
            chunk = os.read(self.process.stdout.fileno(), 65536)
            if not chunk:
                raise ACPError("ACP stdio closed before completing the response")
            self._buffer.extend(chunk)

    def close(self) -> None:
        self._selector.close()


@dataclass
class ACPResult:
    session_id: str
    model: str
    messages: list[str] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    tool_outcomes: list[dict[str, Any]] = field(default_factory=list)
    token_usage: dict[str, int] = field(default_factory=dict)
    tools_attempted: int = 0
    tools_succeeded: int = 0
    tools_failed: int = 0
    tools_denied: int = 0
    stop_reason: Optional[str] = None
    error: Optional[str] = None
    agent_capabilities: dict[str, Any] = field(default_factory=dict)
    config_options: list[dict[str, Any]] = field(default_factory=list)
    reported_context_tokens: Optional[int] = None


class ACPClient:
    """Run initialize/session/config/prompt over an injected JSON-RPC transport."""

    def __init__(self, transport: Any, *, approval: Optional[Callable[[dict[str, Any]], bool]] = None,
                 allow_tools: bool = False, clock: Callable[[], float] = time.monotonic):
        self.transport = transport
        self.approval = approval
        self.allow_tools = allow_tools
        self.clock = clock
        self._request_id = 0
        self.session_id: Optional[str] = None
        self._prompt_request_id: Optional[int] = None
        self.events: list[dict[str, Any]] = []
        self.result: Optional[ACPResult] = None
        self._tool_status: dict[str, str] = {}

    def _send_request(self, method: str, params: dict[str, Any]) -> int:
        self._request_id += 1
        request_id = self._request_id
        self.transport.send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        return request_id

    def _permission_response(self, request: dict[str, Any]) -> None:
        request_id = request.get("id")
        params = request.get("params")
        if isinstance(request_id, bool) or not isinstance(request_id, (int, str)) or not isinstance(params, dict):
            raise ACPError("Malformed ACP permission request")
        if params.get("sessionId") != self.session_id:
            raise ACPError("ACP permission request belongs to a different session")
        tool_call = params.get("toolCall")
        options = params.get("options")
        if not isinstance(tool_call, dict) or not isinstance(options, list):
            raise ACPError("ACP permission request omits tool details or options")
        allow = False
        if self.allow_tools and self.approval is not None:
            try:
                allow = bool(self.approval({"session_id": self.session_id, "tool_call": tool_call,
                                            "options": options}))
            except Exception:
                allow = False
        eligible = [o for o in options if isinstance(o, dict) and o.get("kind") == "allow_once"
                    and isinstance(o.get("optionId"), str) and o["optionId"]]
        reject = [o for o in options if isinstance(o, dict) and o.get("kind") == "reject_once"
                  and isinstance(o.get("optionId"), str) and o["optionId"]]
        if allow and len(eligible) == 1:
            outcome = {"outcome": "selected", "optionId": eligible[0]["optionId"]}
        elif not allow and len(reject) == 1:
            outcome = {"outcome": "selected", "optionId": reject[0]["optionId"]}
        else:
            outcome = {"outcome": "cancelled"}
        self.transport.send({"jsonrpc": "2.0", "id": request_id,
                             "result": {"outcome": outcome}})
        granted = bool(allow and outcome.get("optionId") and len(eligible) == 1)
        self.events.append({"type": "permission", "tool_call_id": tool_call.get("toolCallId"),
                            "decision": "allow-once" if granted else
                                        "reject-once" if outcome.get("optionId") else "cancelled"})
        if not granted and self.result:
            self.result.tools_attempted = max(1, self.result.tools_attempted)
            self.result.tools_denied += 1

    def _notification(self, message: dict[str, Any]) -> None:
        method, params = message.get("method"), message.get("params")
        if not isinstance(params, dict):
            raise ACPError("ACP notification requires params")
        if self.session_id and params.get("sessionId") != self.session_id:
            raise ACPError("ACP event belongs to a different session")
        update = params.get("update", {})
        if not isinstance(update, dict):
            raise ACPError("Malformed ACP session update")
        if update.get("sessionUpdate") == "agent_message_chunk":
            content = update.get("content")
            if isinstance(content, dict) and content.get("type") == "text" and isinstance(content.get("text"), str):
                self.result.messages.append(content["text"])
        if update.get("sessionUpdate") == "tool_call":
            self.result.tools_attempted += 1
            self.result.events.append({"type": "tool", "tool_call_id": update.get("toolCallId"),
                                      "name": update.get("name"), "kind": update.get("kind"),
                                      "status": update.get("status", "pending")})
        elif update.get("sessionUpdate") == "tool_call_update":
            status = update.get("status")
            self.result.events.append({"type": "tool-update", "tool_call_id": update.get("toolCallId"),
                                      "status": status})
            outcome: dict[str, Any] = {"tool_call_id": update.get("toolCallId"), "status": status}
            content = update.get("content")
            if isinstance(content, list):
                snippets = [item.get("text") for item in content if isinstance(item, dict)
                            and item.get("type") == "content" and isinstance(item.get("text"), str)]
                if snippets:
                    outcome["content"] = "\n".join(snippets)[:MAX_TEXT_BYTES]
            raw_output = update.get("rawOutput")
            if isinstance(raw_output, dict):
                for key in ("exitCode", "exit_code"):
                    if isinstance(raw_output.get(key), int) and not isinstance(raw_output.get(key), bool):
                        outcome["exit_code"] = raw_output[key]
                        break
                for key in ("stdout", "output", "stderr"):
                    value = raw_output.get(key)
                    if isinstance(value, str):
                        outcome[key] = value[:MAX_TEXT_BYTES]
            if len(outcome) > 2:
                self.result.tool_outcomes.append(outcome)
            tool_id = str(update.get("toolCallId") or "")
            prior_status = self._tool_status.get(tool_id)
            if status == "completed" and prior_status != "completed":
                self.result.tools_succeeded += 1
            elif status == "failed" and prior_status != "failed":
                self.result.tools_failed += 1
            if tool_id:
                self._tool_status[tool_id] = str(status)
        usage = update.get("usage") or params.get("usage")
        if isinstance(usage, dict):
            normalized = {}
            for key, value in usage.items():
                if key in ("inputTokens", "outputTokens", "thoughtTokens", "cachedReadTokens"):
                    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_USAGE_TOKENS:
                        raise ACPError("ACP returned invalid token usage")
                    normalized[key] = value
            if normalized:
                self.result.token_usage.update(normalized)
        self.events.append({"type": "notification", "method": method})
        if len(self.events) > MAX_EVENTS:
            raise ACPError("ACP session exceeded event limit")

    def _await(self, request_id: int, deadline: float) -> dict[str, Any]:
        while True:
            message = self.transport.receive(deadline)
            if "method" in message and "id" in message:
                if message["method"] == "session/request_permission":
                    self._permission_response(message)
                else:
                    self.transport.send({"jsonrpc": "2.0", "id": message["id"],
                                         "error": {"code": -32601, "message": "Method not supported"}})
                continue
            if message.get("method"):
                self._notification(message)
                continue
            if message.get("id") != request_id:
                raise ACPError("ACP response ID does not match outstanding request")
            if "error" in message:
                raise ACPError("ACP request failed: " + str(message["error"].get("message", "unknown error"))[:200])
            result = message.get("result")
            if not isinstance(result, dict):
                raise ACPError("ACP response has no result object")
            return result

    def run(self, *, cwd: str, prompt: str, model: str, timeout_seconds: int) -> ACPResult:
        if not os.path.isabs(cwd) or not prompt.strip() or not model or not 1 <= timeout_seconds <= 86_400:
            raise ACPError("ACP session requires an absolute workspace, prompt, model, and bounded deadline")
        if len(prompt.encode("utf-8")) > MAX_TEXT_BYTES:
            raise ACPError("ACP prompt exceeds the configured size limit")
        deadline = self.clock() + timeout_seconds
        initialize_id = self._send_request("initialize", {
            "protocolVersion": 1,
            "clientInfo": {"name": "rootedops-mac-ai", "version": "1.7.0"},
            "clientCapabilities": {},
        })
        init = self._await(initialize_id, deadline)
        if init.get("protocolVersion") != 1 or not isinstance(init.get("agentCapabilities"), dict):
            raise ACPError("Antigravity did not negotiate ACP protocol version 1")
        session_id_req = self._send_request("session/new", {"cwd": cwd, "mcpServers": []})
        session = self._await(session_id_req, deadline)
        sid = session.get("sessionId")
        if not isinstance(sid, str) or not sid.strip() or len(sid) > 256:
            raise ACPError("Antigravity returned an invalid session ID")
        self.session_id = sid
        config_options = session.get("configOptions", [])
        self.result = ACPResult(sid, model, agent_capabilities=init["agentCapabilities"])
        if isinstance(config_options, list):
            self.result.config_options = [
                {key: opt[key] for key in ("id", "name", "category", "type", "currentValue") if key in opt}
                for opt in config_options if isinstance(opt, dict)
            ]
            context_option = next((opt for opt in config_options if isinstance(opt, dict)
                                   and opt.get("id") in ("context_size", "contextSize", "context")), None)
            if context_option:
                value = context_option.get("currentValue")
                if isinstance(value, int) and not isinstance(value, bool):
                    self.result.reported_context_tokens = value
                elif isinstance(value, str):
                    normalized = value.strip().lower().replace(",", "")
                    if normalized.isdigit():
                        self.result.reported_context_tokens = int(normalized)
                    elif normalized.endswith("m") and normalized[:-1].isdigit():
                        self.result.reported_context_tokens = int(normalized[:-1]) * 1_000_000
                    elif normalized.endswith("k") and normalized[:-1].isdigit():
                        self.result.reported_context_tokens = int(normalized[:-1]) * 1_000
        model_option = next((opt for opt in config_options if isinstance(opt, dict) and opt.get("id") == "model"), None)
        if model_option is not None:
            def option_values(items):
                values = []
                if isinstance(items, list):
                    for entry in items:
                        if not isinstance(entry, dict):
                            continue
                        if isinstance(entry.get("value"), str):
                            values.append(entry["value"])
                        values.extend(option_values(entry.get("options")))
                return values
            values = option_values(model_option.get("options"))
            if model not in values:
                raise ACPError("Requested Antigravity model is not an advertised session option")
            set_id = self._send_request("session/set_config_option", {"sessionId": sid, "configId": "model", "value": model})
            configured = self._await(set_id, deadline)
            configs = configured.get("configOptions", [])
            selected = next((opt.get("currentValue") for opt in configs if isinstance(opt, dict) and opt.get("id") == "model"), None)
            if selected != model:
                raise ACPError("Antigravity did not confirm the exact requested model")
        elif model_option is None and model and session.get("model") != model:
            raise ACPError("Exact Antigravity model identity is unverified by ACP session configuration")
        return self.prompt_turn(prompt, timeout_seconds=max(1, int(deadline - self.clock())))

    def prompt_turn(self, prompt: str, *, timeout_seconds: int,
                    images: Sequence[Mapping[str, str]] = ()) -> ACPResult:
        """Send another bounded turn in the current authenticated session."""
        if not self.session_id or self.result is None:
            raise ACPError("ACP session must be initialized before prompting")
        if not prompt.strip() or not 1 <= timeout_seconds <= 86_400:
            raise ACPError("ACP turn requires nonempty text and a bounded deadline")
        if len(prompt.encode("utf-8")) > MAX_TEXT_BYTES:
            raise ACPError("ACP prompt exceeds the configured size limit")
        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        total_image_bytes = 0
        for image in images:
            if not isinstance(image, Mapping) or set(image) != {"data", "mimeType"}:
                raise ACPError("ACP images require inline data and an explicit MIME type")
            mime = image.get("mimeType")
            data = image.get("data")
            if mime not in ("image/png", "image/jpeg", "image/webp") or not isinstance(data, str):
                raise ACPError("ACP image type or data is invalid")
            try:
                image_data = base64.b64decode(data, validate=True)
            except (ValueError, TypeError) as exc:
                raise ACPError("ACP image data must be valid base64") from exc
            total_image_bytes += len(image_data)
            if total_image_bytes > 8_000_000:
                raise ACPError("ACP image evidence exceeds the bounded size")
            content.append({"type": "image", "data": data, "mimeType": mime})
        deadline = self.clock() + timeout_seconds
        prompt_id = self._send_request("session/prompt", {"sessionId": self.session_id, "prompt": content})
        self._prompt_request_id = prompt_id
        try:
            final = self._await(prompt_id, deadline)
        except TimeoutError:
            self.cancel()
            raise
        self.result.stop_reason = final.get("stopReason")
        usage = final.get("usage")
        if isinstance(usage, dict):
            for key, value in usage.items():
                if key in ("inputTokens", "outputTokens", "thoughtTokens", "cachedReadTokens"):
                    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_USAGE_TOKENS:
                        raise ACPError("ACP returned invalid final token usage")
                    self.result.token_usage[key] = value
        self.result.events = self.events[-MAX_EVENTS:]
        if sum(len(text.encode("utf-8", "replace")) for text in self.result.messages) > MAX_TEXT_BYTES:
            raise ACPError("ACP response text exceeded the configured size limit")
        if self.result.stop_reason != "end_turn":
            self.result.error = "prompt-did-not-end-turn"
        elif self.result.tools_failed or self.result.tools_denied:
            self.result.error = "tool-denied-or-failed"
        elif not any(message.strip() for message in self.result.messages) and not self.result.tool_outcomes:
            self.result.error = "empty-response"
        return self.result

    def cancel(self) -> None:
        if self.session_id:
            try:
                self.transport.send({"jsonrpc": "2.0", "method": "session/cancel", "params":{"sessionId":self.session_id}})
            except (OSError, ACPError):
                pass
        if self._prompt_request_id is not None:
            try:
                self.transport.send({"jsonrpc": "2.0", "method": "$/cancel_request",
                                    "params":{"requestId":self._prompt_request_id}})
            except (OSError, ACPError):
                pass


def start_remote_acp(profile: Any) -> subprocess.Popen[bytes]:
    """Start the fixed, strict-SSH ACP command; never use agent forwarding."""
    from .remote import build_ssh_base_command
    cmd = [*build_ssh_base_command(profile), 'exec "$HOME/.local/bin/agy" acp --stdio --sandbox']
    return subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=True, bufsize=0)


def stop_remote_acp(process: subprocess.Popen[bytes], *, grace_seconds: float = 2.0) -> None:
    """Stop the SSH process group by its parent-owned process handle, never a PID file."""
    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=grace_seconds)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=grace_seconds)
        except ProcessLookupError:
            pass
