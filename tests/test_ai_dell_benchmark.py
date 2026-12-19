import importlib.util
import json
from pathlib import Path
import socket
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ai_dell_benchmark", ROOT / "scripts" / "ai_dell_benchmark.py")
bench = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bench)


def _loopback_resolver(host, port):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]


class _FakeResp:
    def __init__(self, payload):
        self._bytes = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return self._bytes


class DellBenchmarkTests(unittest.TestCase):
    def test_analyze_runtime_flags_cpu_spill_and_context_mismatch(self):
        ps = {"models": [{
            "name": "gpt-oss-mac-ai:32k",
            "size": int(14.13 * 1e9),
            "size_vram": int(2.18 * 1e9),
            "context_length": 32768,
        }]}
        out = bench.analyze_runtime_state(ps, reported_omnigent_ctx=18000, reported_omnigent_pct=9.0)
        entry = out["loaded_models"][0]
        self.assertTrue(entry["cpu_spill_likely"])
        self.assertTrue(entry["context_mismatch"])
        self.assertEqual(entry["omnigent_implied_context_window"], 200000)

    def test_inspect_dell_is_read_only_no_inference(self):
        seen = []

        def opener(req, timeout=10):
            seen.append((req.method, req.full_url))
            if req.full_url.endswith("/api/tags"):
                return _FakeResp({"models": [{"name": "gpt-oss-mac-ai:32k"}]})
            return _FakeResp({"models": [{"name": "gpt-oss-mac-ai:32k", "size": 14000, "size_vram": 2000,
                                          "context_length": 32768}]})

        out = bench.inspect_dell("http://127.0.0.1:11435", opener=opener, resolver=_loopback_resolver)
        self.assertFalse(out["inference_executed"])
        self.assertEqual([m for m, _ in seen], ["GET", "GET"])
        self.assertEqual(out["available_models"], ["gpt-oss-mac-ai:32k"])

    def test_benchmark_synthetic_compares_both_endpoints(self):
        def opener(req, timeout=10):
            if req.full_url.endswith("/api/generate"):
                return _FakeResp({"response": "OK", "eval_count": 2, "eval_duration": 1_000_000_000})
            return _FakeResp({"choices": [{"message": {"content": "OK"}}], "usage": {"completion_tokens": 2}})

        out = bench.benchmark_synthetic("http://127.0.0.1:11435", "gpt-oss-mac-ai:32k",
                                        opener=opener, resolver=_loopback_resolver)
        self.assertTrue(out["inference_executed"])
        self.assertTrue(out["runs"]["ollama_generate"]["ok"])
        self.assertEqual(out["runs"]["ollama_generate"]["tokens_per_second"], 2.0)
        self.assertTrue(out["runs"]["openai_chat_completions"]["ok"])


if __name__ == "__main__":
    unittest.main()
