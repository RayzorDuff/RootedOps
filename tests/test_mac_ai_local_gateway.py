"""Offline policy tests for the parent-held local Ollama inference gateway."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from mac_ai.local_gateway import GATEWAY_PATH, LocalInferenceGateway

MODEL = "qwen3.5-opencode:16k"
DIGEST = "a" * 64


def request(model=MODEL, **overrides):
    value = {"model": model, "messages": [{"role": "user", "content": "hello"}],
             "max_tokens": 64, "stream": False}
    value.update(overrides)
    return json.dumps(value).encode()


class LocalGatewayTests(unittest.TestCase):
    def setUp(self):
        self.verified = []
        self.forwarded = []
        self.gateway = LocalInferenceGateway(
            MODEL, DIGEST, context_tokens=1024, max_output_tokens=256,
            timeout_seconds=30,
            verify_model=lambda model: self.verified.append(model) or DIGEST,
            forward=lambda body, timeout: self.forwarded.append((body, timeout)) or
                (200, {"content-type": "application/json"},
                 json.dumps({"model": MODEL, "choices": []}).encode()),
        )
        self.headers = {"Authorization": "Bearer " + self.gateway.token,
                        "Content-Type": "application/json"}

    def dispatch(self, body=None, path=GATEWAY_PATH, headers=None):
        return self.gateway.dispatch(path, headers or self.headers, body or request())

    def test_exact_inference_route_and_fixed_local_model(self):
        status, headers, body = self.dispatch()
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["model"], MODEL)
        self.assertEqual(self.verified, [MODEL])
        self.assertEqual(len(self.forwarded), 1)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertNotIn("127.0.0.1:11434", json.dumps(self._provider_config()))

    def _provider_config(self):
        from mac_ai.ollama_local import ollama_opencode_config
        _, config = ollama_opencode_config(MODEL, 1024, tools=False, write=False,
                                           gateway_url="http://127.0.0.1:48321/v1",
                                           gateway_token=self.gateway.token)
        return config

    def test_other_paths_and_wrong_models_never_forward(self):
        self.assertEqual(self.dispatch(path="/api/tags")[0], 404)
        self.assertEqual(self.dispatch(path="/v1/models")[0], 404)
        self.assertEqual(self.dispatch(body=request("other/model:latest"))[0], 403)
        self.assertEqual(self.forwarded, [])

    def test_bearer_is_required_and_never_echoed(self):
        status, _, body = self.dispatch(headers={"Content-Type": "application/json"})
        self.assertEqual(status, 403)
        self.assertNotIn(self.gateway.token.encode(), body)
        self.assertEqual(self.forwarded, [])

    def test_cloud_and_digest_are_rechecked_before_every_request(self):
        calls = []
        self.gateway._verify_model = lambda model: calls.append(model) or DIGEST
        self.assertEqual(self.dispatch()[0], 200)
        self.assertEqual(self.dispatch()[0], 200)
        self.assertEqual(calls, [MODEL, MODEL])
        self.gateway._verify_model = lambda _model: "b" * 64
        self.assertEqual(self.dispatch()[0], 503)
        self.assertEqual(len(self.forwarded), 2)

    def test_streaming_and_content_limits_are_rejected(self):
        self.assertEqual(self.dispatch(body=request(stream="true"))[0], 400)
        self.assertEqual(self.dispatch(body=request(max_tokens=257))[0], 413)
        self.assertEqual(self.dispatch(body=request(max_completion_tokens=257))[0], 413)
        too_much = request(messages=[{"role": "user", "content": "x" * 2048}])
        self.assertEqual(self.dispatch(body=too_much)[0], 413)
        self.assertEqual(self.dispatch(body=b"x" * 1_000_001)[0], 413)
        self.assertEqual(self.forwarded, [])

    def test_streaming_client_receives_buffered_text_and_tools(self):
        for message, reason in [
            ({"role": "assistant", "content": "hello", "reasoning_content": "thought"}, "stop"),
            ({"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": "shell", "arguments": "{}"}}
            ]}, "tool_calls"),
        ]:
            upstream = {"model": MODEL, "id": "completion", "choices": [
                {"index": 0, "message": message, "finish_reason": reason}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}}
            def forward(body, timeout):
                data = json.loads(body)
                self.assertIs(data["stream"], False)
                self.assertEqual(data["max_tokens"], 64)
                self.assertNotIn("stream_options", data)
                self.assertNotIn("options", data)
                return 200, {"content-type": "application/json"}, json.dumps(upstream).encode()
            self.gateway._forward = forward
            status, headers, body = self.dispatch(body=request(stream=True,
                stream_options={"include_usage": True}, options={"num_predict": -1}))
            self.assertEqual(status, 200)
            self.assertEqual(headers["Content-Type"], "text/event-stream")
            parts = body.decode().split("\n\n")
            first = json.loads(parts[0][6:])
            finish = json.loads(parts[1][6:])
            self.assertEqual(first["model"], MODEL)
            self.assertEqual(finish["choices"][0]["finish_reason"], reason)
            self.assertEqual(finish["usage"]["total_tokens"], 15)
            self.assertEqual(parts[2], "data: [DONE]")
            if reason == "tool_calls":
                self.assertEqual(first["choices"][0]["delta"]["tool_calls"][0]["index"], 0)
            else:
                self.assertEqual(first["choices"][0]["delta"]["content"], "hello")

    def test_stream_rejects_incomplete_completion(self):
        self.assertEqual(self.dispatch(body=request(stream=True))[0], 502)

    def test_only_json_requests_and_well_formed_messages_are_forwarded(self):
        self.assertEqual(self.dispatch(headers={**self.headers, "Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.dispatch(body=b"not json")[0], 400)
        self.assertEqual(self.dispatch(body=request(messages=[{"role": "function", "content": "x"}]))[0], 400)
        self.assertEqual(self.forwarded, [])

    def test_redirect_and_failed_upstream_are_never_followed(self):
        self.gateway._forward = lambda _body, _timeout: (302, {"location": "https://example.invalid"}, b"")
        status, _, body = self.dispatch()
        self.assertEqual(status, 502)
        self.assertNotIn(b"example.invalid", body)
        self.gateway._forward = lambda *_args: (_ for _ in ()).throw(TimeoutError())
        self.assertEqual(self.dispatch()[0], 502)

    def test_wrong_response_model_and_non_json_response_fail_closed(self):
        self.gateway._forward = lambda *_args: (200, {"content-type": "application/json"},
                                                 b'{"model":"other"}')
        self.assertEqual(self.dispatch()[0], 502)
        self.gateway._forward = lambda *_args: (200, {"content-type": "text/html"}, b"ok")
        self.assertEqual(self.dispatch()[0], 502)

    def test_gateway_deadline_is_enforced(self):
        now = [0.0]
        gateway = LocalInferenceGateway(MODEL, DIGEST, context_tokens=1024,
                                        max_output_tokens=64, timeout_seconds=1,
                                        verify_model=lambda _model: DIGEST,
                                        forward=lambda *_args: (200, {}, b'{"model":"qwen3.5-opencode:16k"}'),
                                        clock=lambda: now[0])
        headers = {"Authorization": "Bearer " + gateway.token, "Content-Type": "application/json"}
        now[0] = 2
        self.assertEqual(gateway.dispatch(GATEWAY_PATH, headers, request())[0], 504)

    def test_assignment_request_budget_and_failed_reservations_are_consumed(self):
        gateway = LocalInferenceGateway(MODEL, DIGEST, context_tokens=1024,
            max_output_tokens=128, timeout_seconds=30, max_requests=1, max_tokens=1024,
            verify_model=lambda _model: DIGEST,
            forward=lambda *_args: (_ for _ in ()).throw(TimeoutError()))
        headers = {"Authorization": "Bearer " + gateway.token, "Content-Type": "application/json"}
        self.assertEqual(gateway.dispatch(GATEWAY_PATH, headers, request())[0], 502)
        reserved = gateway.reserved_tokens
        self.assertGreater(reserved, 0)
        self.assertEqual(gateway.dispatch(GATEWAY_PATH, headers, request())[0], 429)
        self.assertEqual(gateway.requests, 1)
        self.assertEqual(gateway.reserved_tokens, reserved)
        self.assertEqual(gateway.rejections["request_budget_exceeded"], 1)

    def test_tool_schema_and_framing_are_in_token_reservation(self):
        self.gateway._forward = lambda *_args: (_ for _ in ()).throw(TimeoutError())
        small = self.dispatch(body=request())[0]
        reserved_small = self.gateway.reserved_tokens
        self.gateway.reserved_tokens = self.gateway.requests = 0
        large_tools = [{"type": "function", "function": {"name": "shell", "description": "x" * 500,
                       "parameters": {"type": "object", "properties": {}}}}]
        self.assertEqual(self.dispatch(body=request(tools=large_tools))[0], 502)
        self.assertGreater(self.gateway.reserved_tokens, reserved_small)


class DellInferenceTests(unittest.TestCase):
    def test_exact_dell_model_routes_to_tunnel_and_pinned_digest(self):
        from mac_ai import ollama_local as adapter
        with patch.object(adapter.ollama_handoff, "verify_model", return_value=adapter.DELL_DIGEST) as verify:
            self.assertEqual(adapter.verify_inference_model(adapter.DELL_MODEL), adapter.DELL_DIGEST)
            verify.assert_called_once_with(adapter.DELL_MODEL, port=11435)
        with patch.object(adapter.ollama_handoff, "verify_model", return_value="a" * 64):
            with self.assertRaisesRegex(adapter.ContractError, "approved digest"):
                adapter.verify_inference_model(adapter.DELL_MODEL)
        with patch.object(adapter, "_forward_to_ollama", return_value=(200, {}, b"ok")) as forward:
            adapter.inference_gateway_options(adapter.DELL_MODEL)["forward"](b"request", 300)
            forward.assert_called_once_with(b"request", 300, port=11435)
        self.assertEqual(adapter.inference_gateway_options(MODEL), {})

    def test_dell_32k_route_digest_and_context_ceiling(self):
        from mac_ai import ollama_local as adapter
        model = "gpt-oss-mac-ai:32k"
        digest = "1a1598a63d162fab710db9243f19b8968d022179593a3233a833a04aa6e20f0c"
        with patch.object(adapter.ollama_handoff, "verify_model", return_value=digest) as verify:
            self.assertEqual(adapter.verify_inference_model(model), digest)
            verify.assert_called_once_with(model, port=11435)
        with patch.object(adapter.ollama_handoff, "verify_model", return_value=adapter.DELL_DIGEST):
            with self.assertRaises(adapter.ContractError):
                adapter.verify_inference_model(model)
        adapter.verify_context_budget(model, 32768)
        with self.assertRaises(adapter.ContractError):
            adapter.verify_context_budget(model, 32769)
        with patch.object(adapter, "_forward_to_ollama", return_value=(200, {}, b"ok")) as forward:
            adapter.inference_gateway_options(model)["forward"](b"request", 300)
            forward.assert_called_once_with(b"request", 300, port=11435)

    def test_context_rejection_is_not_authentication_failure(self):
        from mac_ai.ollama_local import local_failure_category
        event = {"type": "error", "error": {"status": 413, "response": {"body": json.dumps(
            {"error": {"type": "rootedops_local_gateway", "code": "context_limit_exceeded"}})}}}
        self.assertEqual(local_failure_category(json.dumps(event).encode(), b""), "context_limit_exceeded")

    def test_dell_policy_and_catalog_use_same_tunnel(self):
        import ollama_handoff
        from mac_ai.ollama_local import DELL_MODEL, DELL_DIGEST
        with patch.object(ollama_handoff, "ollama_json", side_effect=[
            {"cloud": {"disabled": True}},
            {"models": [{"name": DELL_MODEL, "digest": DELL_DIGEST}]},
        ]) as query:
            self.assertEqual(ollama_handoff.verify_model(DELL_MODEL, port=11435), DELL_DIGEST)
            self.assertEqual([call.kwargs["port"] for call in query.call_args_list], [11435, 11435])
        with patch.object(ollama_handoff, "ollama_json", return_value={"cloud": {"disabled": False}}):
            with self.assertRaises(ollama_handoff.HandoffError):
                ollama_handoff.verify_model(DELL_MODEL, port=11435)

    def test_upstream_header_timeout_allows_slow_inference(self):
        from mac_ai.local_gateway import _forward_to_ollama
        with patch("mac_ai.local_gateway.http.client.HTTPConnection") as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 200
            response.read1.side_effect = [b"{}", b""]
            _forward_to_ollama(b"{}", 300, port=11435)
            connect.assert_called_once_with("127.0.0.1", 11435, timeout=300)

    def test_client_timeout_matches_assignment(self):
        from mac_ai.ollama_local import ollama_opencode_config, DELL_MODEL
        identity, config = ollama_opencode_config(DELL_MODEL, 16384, tools=True, write=True,
            gateway_url="http://127.0.0.1:48321/v1", gateway_token="x" * 32, timeout_ms=900000)
        settings = config["providers"][identity]["settings"]
        self.assertEqual(settings["timeout"], 900000)
        self.assertNotIn("11435", settings["baseURL"])


if __name__ == "__main__":
    unittest.main()
