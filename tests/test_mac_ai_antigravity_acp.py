"""ACP v1 session, model, permission, output, and cancellation contracts."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from mac_ai.antigravity_acp import ACPClient, ACPError


def response(request_id, result):
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def permission(session="sess-1", command="wc -l fixture.txt"):
    return {"jsonrpc": "2.0", "id": 90, "method": "session/request_permission", "params": {
        "sessionId": session,
        "toolCall": {"toolCallId": "tool-1", "name": "run_command", "rawInput": {"command": command}},
        "options": [{"optionId": "allow", "name": "Allow once", "kind": "allow_once"},
                    {"optionId": "deny", "name": "Deny", "kind": "reject_once"}],
    }}


class FakeTransport:
    def __init__(self, messages):
        self.messages = list(messages)
        self.sent = []

    def send(self, message):
        self.sent.append(message)

    def receive(self, deadline):
        if not self.messages:
            raise TimeoutError("fixture exhausted")
        return self.messages.pop(0)


def session_messages(*, model="gemini-4-hydrogen-high", permission_request=None, second_turn=False):
    messages = [
        response(1, {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}),
        response(2, {"sessionId": "sess-1", "configOptions": [{"id": "model", "type": "select",
            "currentValue": model, "options": [{"value": model, "name": "Hydrogen High"}]}]}),
        response(3, {"configOptions": [{"id": "model", "currentValue": model,
            "options": [{"value": model, "name": "Hydrogen High"}]}]}),
    ]
    if permission_request:
        messages.extend([permission_request,
            {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "sess-1", "update": {
                "sessionUpdate": "tool_call", "toolCallId": "tool-1", "name": "run_command", "kind": "execute", "status": "pending"}}},
            {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "sess-1", "update": {
                "sessionUpdate": "tool_call_update", "toolCallId": "tool-1", "status": "completed"}}},
        ])
    messages.extend([
        {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "sess-1", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "1 fixture.txt"},
            "usage": {"inputTokens": 230, "outputTokens": 8}}}},
        response(4, {"stopReason": "end_turn", "usage": {"inputTokens": 230, "outputTokens": 8}}),
    ])
    return messages


class AntigravityACPTests(unittest.TestCase):
    def test_supervised_permission_grants_exact_allow_once_and_records_usage(self):
        transport = FakeTransport(session_messages(permission_request=permission()))
        seen = []
        client = ACPClient(transport, allow_tools=True, approval=lambda item: seen.append(item) or True)
        result = client.run(cwd="/private/run/workspace", prompt="Count fixture lines", model="gemini-4-hydrogen-high", timeout_seconds=10)
        self.assertEqual(result.model, "gemini-4-hydrogen-high")
        self.assertEqual(result.session_id, "sess-1")
        self.assertEqual(result.messages, ["1 fixture.txt"])
        self.assertEqual(result.token_usage, {"inputTokens": 230, "outputTokens": 8})
        self.assertEqual(result.tools_succeeded, 1)
        decision = next(item for item in transport.sent if item.get("id") == 90)
        self.assertEqual(decision["result"]["outcome"], {"outcome": "selected", "optionId": "allow"})
        self.assertEqual(seen[0]["tool_call"]["rawInput"]["command"], "wc -l fixture.txt")

    def test_noninteractive_and_cancellation_probes_never_grant_shell(self):
        transport = FakeTransport(session_messages(permission_request=permission()))
        client = ACPClient(transport, allow_tools=False, approval=lambda _item: self.fail("must not prompt"))
        result = client.run(cwd="/private/run/workspace", prompt="Count fixture lines", model="gemini-4-hydrogen-high", timeout_seconds=10)
        decision = next(item for item in transport.sent if item.get("id") == 90)
        self.assertEqual(decision["result"]["outcome"], {"outcome": "selected", "optionId": "deny"})
        self.assertEqual(result.tools_denied, 1)
        self.assertEqual(result.error, "tool-denied-or-failed")

    def test_exact_model_session_identity_and_prompt_deadline_fail_closed(self):
        transport = FakeTransport(session_messages(model="gemini-4-hydrogen-low"))
        client = ACPClient(transport)
        with self.assertRaisesRegex(ACPError, "not an advertised"):
            client.run(cwd="/private/run/workspace", prompt="hello", model="gemini-4-hydrogen-high", timeout_seconds=10)

        wrong_session = session_messages(permission_request=permission(session="other-session"))
        client = ACPClient(FakeTransport(wrong_session), allow_tools=True, approval=lambda _item: True)
        with self.assertRaisesRegex(ACPError, "different session"):
            client.run(cwd="/private/run/workspace", prompt="hello", model="gemini-4-hydrogen-high", timeout_seconds=10)

    def test_prompt_turn_reuses_session_and_images_are_bounded(self):
        transport = FakeTransport(session_messages())
        client = ACPClient(transport)
        first = client.run(cwd="/private/run/workspace", prompt="first", model="gemini-4-hydrogen-high", timeout_seconds=10)
        transport.messages.extend([
            {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "sess-1", "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": " second"}}}},
            response(5, {"stopReason": "end_turn"}),
        ])
        second = client.prompt_turn("continue", timeout_seconds=10, images=[{"data": "aGVsbG8=", "mimeType": "image/png"}])
        self.assertEqual(first.session_id, second.session_id)
        self.assertEqual(second.messages, ["1 fixture.txt", " second"])
        prompt = next(item for item in transport.sent if item.get("method") == "session/prompt" and item.get("id") == 5)
        self.assertEqual(prompt["params"]["prompt"][1], {"type": "image", "data": "aGVsbG8=", "mimeType": "image/png"})
        with self.assertRaisesRegex(ACPError, "inline data"):
            client.prompt_turn("bad image", timeout_seconds=1, images=[{"uri": "https://example.invalid/x.png"}])
        with self.assertRaisesRegex(ACPError, "valid base64"):
            client.prompt_turn("bad image", timeout_seconds=1, images=[{"data": "%%", "mimeType": "image/png"}])


if __name__ == "__main__":
    unittest.main()
