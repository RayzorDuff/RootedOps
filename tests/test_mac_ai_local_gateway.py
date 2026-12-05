"""Offline policy tests for the parent-held local Ollama inference gateway."""
import json
from pathlib import Path
import sys
import unittest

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
        self.assertEqual(self.dispatch(body=request(stream=True))[0], 400)
        self.assertEqual(self.dispatch(body=request(max_tokens=257))[0], 413)
        self.assertEqual(self.dispatch(body=request(max_completion_tokens=257))[0], 413)
        too_much = request(messages=[{"role": "user", "content": "x" * 2048}])
        self.assertEqual(self.dispatch(body=too_much)[0], 413)
        self.assertEqual(self.dispatch(body=b"x" * 1_000_001)[0], 413)
        self.assertEqual(self.forwarded, [])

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


if __name__ == "__main__":
    unittest.main()
