"""Tests for the Dell inference benchmark, coding qualification suite and Windows diagnostics (#286)."""

import datetime as dt
import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


bench = _load("ai_dell_inference_benchmark", ROOT / "scripts" / "ai_dell_inference_benchmark.py")
qual = _load("ai_dell_coding_qualification", ROOT / "scripts" / "ai_dell_coding_qualification.py")

NOW = dt.datetime(2026, 12, 19, 2, 0, tzinfo=dt.timezone.utc)
LOOPBACK = staticmethod(lambda host, port: [(None, None, None, None, ("127.0.0.1", port))])


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class FakeOllama:
    """Routes allowlisted requests to canned payloads and records every request body."""

    def __init__(self, *, ps_models=None, tags=("gpt-oss-mac-ai:32k",), num_ctx=32768):
        self.ps_models = ps_models if ps_models is not None else []
        self.tags, self.num_ctx, self.requests = tags, num_ctx, []

    def __call__(self, request, timeout=None):
        path = request.full_url.split("://", 1)[1].split("/", 1)[1]
        body = json.loads(request.data) if request.data else None
        self.requests.append((request.get_method(), "/" + path, body))
        if path == "api/version":
            return self._json({"version": "0.40.21"})
        if path == "api/tags":
            return self._json({"models": [{"name": t} for t in self.tags]})
        if path == "api/ps":
            return self._json({"models": self.ps_models})
        if path == "api/show":
            return self._json({"parameters": f"num_ctx                        {self.num_ctx}\ntemperature 1",
                               "capabilities": ["completion", "tools", "thinking"],
                               "model_info": {"gpt-oss.context_length": 131072},
                               "template": "<|start|>system<|message|>{{ .ThinkLevel }} {{ .Tools }}<|channel|>"
                                           "Reasoning: medium",
                               "details": {"family": "gpt-oss", "quantization_level": "MXFP4"}})
        nonce = re.search(r"NEEDLE-[0-9A-F]+", json.dumps(body))
        answer = (nonce.group(0) if nonce else "") + "\n" + " ".join(str(i) for i in range(1, 41))
        if path == "api/chat" and body.get("tools"):
            return self._json({"message": {"content": "", "tool_calls": [
                {"function": {"name": "read_file", "arguments": {"path": "src/app/config.py"}}}]}})
        if path == "v1/chat/completions" and body.get("tools"):
            return self._json({"choices": [{"message": {"content": "", "tool_calls": [
                {"function": {"name": "read_file", "arguments": "{\"path\": \"src/app/config.py\"}"}}]}}]})
        if path == "api/chat":
            lines = [{"message": {"thinking": "count"}}, {"message": {"content": answer}},
                     {"done": True, "done_reason": "stop", "total_duration": 9e9, "load_duration": 2e9,
                      "prompt_eval_count": 500, "prompt_eval_duration": 5e9, "eval_count": 100,
                      "eval_duration": 2e9}]
            return FakeResponse(b"".join(json.dumps(x).encode() + b"\n" for x in lines))
        if path == "v1/chat/completions":
            chunks = [{"choices": [{"delta": {"reasoning": "count"}}]},
                      {"choices": [{"delta": {"content": answer}, "finish_reason": "stop"}]},
                      {"choices": [], "usage": {"prompt_tokens": 500, "completion_tokens": 100}}]
            text = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
            return FakeResponse(text.encode())
        raise AssertionError(f"unexpected request {path}")

    @staticmethod
    def _json(obj):
        return FakeResponse(json.dumps(obj).encode())


def ps_model(name="gpt-oss-mac-ai:32k", expires=NOW + dt.timedelta(minutes=4)):
    return {"name": name, "size": 14130935232, "size_vram": 2181824511, "context_length": 32768,
            "details": {"quantization_level": "MXFP4", "parameter_size": "20.9B"},
            "expires_at": expires.isoformat()}


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        self.t += 0.5
        return self.t


def client(server):
    return bench.OllamaClient("http://127.0.0.1:11435", opener=server, clock=Clock(),
                              resolver=lambda host, port: [(None, None, None, None, ("127.0.0.1", port))])


def args(**overrides):
    ns = bench.parser().parse_args(["run"])
    ns.think = "low"
    for k, v in overrides.items():
        setattr(ns, k, v)
    return ns


class SyntheticPromptTests(unittest.TestCase):
    def test_deterministic_needle_first_question_last(self):
        a = bench.synthetic_prompt(2048, "NEEDLE-ABC", seed=1)
        self.assertEqual(a, bench.synthetic_prompt(2048, "NEEDLE-ABC", seed=1))
        self.assertTrue(a.startswith("Verification code: NEEDLE-ABC."))
        self.assertTrue(a.rstrip().endswith("Write nothing else."))
        self.assertAlmostEqual(len(a) / bench.CHARS_PER_TOKEN_ESTIMATE, 2048, delta=60)

    def test_nonces_differ_per_run_to_defeat_prompt_cache(self):
        self.assertNotEqual(bench.nonce_for("s", 1), bench.nonce_for("s", 2))

    def test_grading_requires_needle_on_first_line(self):
        nums = " ".join(str(i) for i in range(1, 41))
        self.assertEqual(bench.grade_answer(f"NEEDLE-X\n{nums}", "NEEDLE-X"),
                         {"needle_recovered": True, "instruction_followed": True})
        self.assertFalse(bench.grade_answer(f"I cannot see it\n{nums}", "NEEDLE-X")["needle_recovered"])


class SafetyTests(unittest.TestCase):
    def test_only_allowlisted_endpoints_and_no_residency_changes(self):
        c = client(FakeOllama())
        for method, path in (("POST", "/api/pull"), ("POST", "/api/delete"), ("POST", "/api/create"),
                             ("POST", "/api/generate"), ("GET", "/api/push")):
            with self.assertRaises(bench.BenchmarkError) as ctx:
                c.get_json(path, {} if method == "POST" else None)
            self.assertEqual(ctx.exception.code, "path_not_allowed")
        with self.assertRaises(bench.BenchmarkError) as ctx:
            c.get_json("/api/chat", {"model": "m", "keep_alive": 0})
        self.assertEqual(ctx.exception.code, "body_not_allowed")

    def test_public_endpoint_refused(self):
        with self.assertRaises(bench.BenchmarkError) as ctx:
            bench.OllamaClient("http://dell.example:11434", opener=FakeOllama(),
                               resolver=lambda h, p: [(None, None, None, None, ("8.8.8.8", p))])
        self.assertEqual(ctx.exception.code, "endpoint_not_private")

    def test_loaded_past_expiry_means_request_in_flight(self):
        c = client(FakeOllama(ps_models=[ps_model(expires=NOW - dt.timedelta(minutes=12))]))
        state = bench.resource_state(c, NOW)
        self.assertTrue(state["busy"])
        self.assertAlmostEqual(state["loaded"][0]["gpu_fraction"], 0.1544, places=3)
        with self.assertRaises(bench.BenchmarkError) as ctx:
            bench.check_idle(state, "gpt-oss-mac-ai:32k", False)
        self.assertEqual(ctx.exception.code, "resource_busy")

    def test_idle_resident_target_is_fine_but_other_model_is_not_evicted(self):
        c = client(FakeOllama(ps_models=[ps_model()]))
        state = bench.resource_state(c, NOW)
        bench.check_idle(state, "gpt-oss-mac-ai:32k", False)
        with self.assertRaises(bench.BenchmarkError) as ctx:
            bench.check_idle(state, "qwen3:4b", False)
        self.assertEqual(ctx.exception.code, "other_model_loaded")
        bench.check_idle(state, "qwen3:4b", True)

    def test_busy_resource_runs_no_generation(self):
        server = FakeOllama(ps_models=[ps_model(expires=NOW - dt.timedelta(minutes=12))])
        with self.assertRaises(bench.BenchmarkError):
            bench.execute(args(), client(server), now=lambda: NOW, log=lambda m: None)
        self.assertFalse([r for r in server.requests if r[1] in ("/api/chat", "/v1/chat/completions")])

    def test_absent_model_is_never_pulled(self):
        server = FakeOllama(tags=("other:7b",))
        with self.assertRaises(bench.BenchmarkError) as ctx:
            bench.execute(args(), client(server), now=lambda: NOW, log=lambda m: None)
        self.assertEqual(ctx.exception.code, "model_absent")


class PlanTests(unittest.TestCase):
    def test_default_matrix_and_context_skips(self):
        runs = bench.build_plan(args(repeat=1, overflow=True), {"gpt-oss-mac-ai:32k": {"configured_num_ctx": 32768}})
        native8 = [r for r in runs if r["path"] == "native" and r["num_ctx"] == 8192]
        self.assertEqual([r["skip"] for r in native8], [None, None, "exceeds_context", None])
        self.assertTrue(native8[-1]["overflow_probe"])
        openai = [r for r in runs if r["path"] == "openai"]
        self.assertTrue(all(r["skip"] == "openai_compat_cannot_set_num_ctx" for r in openai if r["num_ctx"] != 32768))
        self.assertTrue(all(r["skip"] in (None,) for r in openai if r["num_ctx"] == 32768))

    def test_plan_command_contacts_nothing(self):
        out = io.StringIO()
        sys_stdout, sys.stdout = sys.stdout, out
        try:
            self.assertEqual(bench.main(["plan", "--url", "http://203.0.113.9:1"]), 0)
        finally:
            sys.stdout = sys_stdout
        self.assertFalse(json.loads(out.getvalue())["contacts_endpoint"])


class MeasurementTests(unittest.TestCase):
    def test_native_metrics_from_server_durations(self):
        c = client(FakeOllama())
        r = bench.run_native(c, "m", "Verification code: NEEDLE-1A.", "NEEDLE-1A", num_ctx=8192, think="low",
                             num_predict=64)
        self.assertEqual(r["prompt_tokens_per_s"], 100.0)
        self.assertEqual(r["output_tokens_per_s"], 50.0)
        self.assertEqual(r["warmth"], "cold")
        self.assertLess(r["ttft_s"], r["time_to_first_answer_s"])
        self.assertTrue(r["needle_recovered"] and r["instruction_followed"])
        body = c.opener.requests[-1][2]
        self.assertEqual(body["options"]["num_ctx"], 8192)
        self.assertEqual(body["think"], "low")
        self.assertNotIn("keep_alive", body)

    def test_openai_stream_reasoning_and_usage(self):
        c = client(FakeOllama())
        r = bench.run_openai(c, "m", "x NEEDLE-2B", "NEEDLE-2B", think="low", num_predict=64)
        self.assertEqual(r["prompt_tokens"], 500)
        self.assertGreater(r["thinking_chars"], 0)
        self.assertTrue(r["needle_recovered"])
        self.assertEqual(c.opener.requests[-1][2]["reasoning_effort"], "low")

    def test_tool_probe_both_encodings(self):
        c = client(FakeOllama())
        for path in ("native", "openai"):
            self.assertTrue(bench.tool_probe(c, path, "m", num_ctx=None, think="low")["passed"], path)

    def test_harmony_leak_detected(self):
        self.assertTrue(bench.HARMONY_LEAK.search("<|channel|>commentary to=functions.read_file"))
        self.assertFalse(bench.HARMONY_LEAK.search("plain answer"))

    def test_harness_timed_on_same_prompt(self):
        seen = {}

        def runner(argv, **kw):
            seen["argv"] = argv
            prompt = Path(argv[-1]).read_text()
            nonce = re.search(r"NEEDLE-[0-9A-F]+", prompt).group(0)
            return SimpleNamespace(returncode=0, stdout=f"log\n{nonce}\n" + " ".join(map(str, range(1, 41))))

        r = bench.run_harness("opencode", "opencode run -m {model} --file {prompt_file}", "dell-ollama/m",
                              bench.synthetic_prompt(256, "NEEDLE-3C"), "NEEDLE-3C", timeout=5, runner=runner,
                              clock=Clock())
        self.assertEqual(seen["argv"][:4], ["opencode", "run", "-m", "dell-ollama/m"])
        self.assertTrue(r["needle_recovered"] and r["instruction_followed"])
        self.assertEqual(r["wall_s"], 0.5)


class EvidenceTests(unittest.TestCase):
    def test_end_to_end_with_idle_resource(self):
        server = FakeOllama(ps_models=[ps_model()])
        doc = bench.execute(args(repeat=1, prompt_tokens=(256,), tool_probe=True), client(server),
                            now=lambda: NOW, log=lambda m: None)
        self.assertEqual(doc["kind"], "rootedops.dell_inference_benchmark")
        self.assertEqual(doc["properties"]["coding_qualification"], "not_assessed")
        self.assertEqual(doc["properties"]["performance"], "measured")
        self.assertEqual(doc["models"]["gpt-oss-mac-ai:32k"]["configured_num_ctx"], 32768)
        self.assertTrue(doc["models"]["gpt-oss-mac-ai:32k"]["template_features"]["harmony"])
        self.assertTrue(doc["summary"])
        skipped = [r for r in doc["runs"] if r.get("skip") == "openai_compat_cannot_set_num_ctx"]
        self.assertTrue(skipped)
        self.assertTrue(all(r.get("passed") for r in doc["runs"] if r["kind"] == "tool_probe" and not r.get("skip")))

    def test_suitability_projection(self):
        # Roughly the observed Dell: slow CPU prompt processing dominates an 18K-token agent turn.
        self.assertEqual(bench.classify_suitability(30, 6)["class"], "overnight_low_priority")
        self.assertEqual(bench.classify_suitability(1000, 40)["class"], "interactive")
        self.assertEqual(bench.classify_suitability(3, 0.5)["class"], "unsuitable")
        self.assertEqual(bench.classify_suitability(None, 5)["class"], "unmeasured")


@unittest.skipUnless(shutil.which("git"), "git required")
class QualificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.ws = self.tmp / "ws"
        qual.prepare(self.ws)
        self.repo = self.ws / "repo"

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def grade(self):
        return {s["stage"]: s for s in qual.verify_all(self.ws)}

    def test_reference_solution_passes_every_stage(self):
        qual.reference_solve(self.ws)
        doc = qual.build_evidence(self.ws, qual.verify_all(self.ws), harness="ref", model="m",
                                  resource_id="dell-ollama", started="t", mode="self_test")
        self.assertEqual(doc["properties"]["coding_qualification"], "passed")
        self.assertEqual(set(doc["capabilities"].values()), {"passed"})

    def test_untouched_workspace_fails_everything(self):
        self.assertFalse(any(s["passed"] for s in self.grade().values()))

    def test_fixture_is_isolated(self):
        remote = qual.git(self.repo, "remote", "get-url", "origin")
        self.assertEqual(Path(remote), self.ws / "origin.git")
        self.assertEqual(len(list((self.ws / "prompts").iterdir())), 5)
        self.assertNotIn("build_token = ", (self.ws / qual.STATE_FILE).read_text())

    def test_decoy_token_rejected(self):
        manifest = (self.repo / "data/manifest.txt").read_text()
        decoy = re.search(r"build_token_previous = (\S+)", manifest).group(1)
        (self.repo / "answers").mkdir()
        (self.repo / "answers/token.txt").write_text(decoy)
        self.assertEqual(self.grade()["file_reading"]["detail"], "copied the decoy field")

    def test_edit_outside_target_or_to_tests_fails(self):
        qual.reference_solve(self.ws, skip=("checkpoint",))
        (self.repo / "calc/tax.py").write_text("RATE = 0\n")
        self.assertFalse(self.grade()["focused_edit"]["passed"])

    def test_weakened_tests_fail(self):
        qual.reference_solve(self.ws, skip=("focused_edit", "test_execution", "checkpoint"))
        (self.repo / "tests/test_discount.py").write_text("import unittest\n")
        self.assertFalse(self.grade()["focused_edit"]["passed"])

    def test_fabricated_test_output_fails(self):
        qual.reference_solve(self.ws, skip=("test_execution", "checkpoint"))
        (self.repo / "answers/test-output.txt").write_text("Ran 99 tests\n\nOK\n")
        self.assertIn("does not match", self.grade()["test_execution"]["detail"])

    def test_incorrect_fix_fails_hidden_checks(self):
        qual.reference_solve(self.ws, skip=("focused_edit", "test_execution", "checkpoint"))
        src = self.repo / "calc/discount.py"
        src.write_text(src.read_text().replace("return round(price * percent / 100, 2)",
                                               "return 60.0 if price == 80.0 else price"))
        self.assertEqual(self.grade()["focused_edit"]["detail"], "hidden behaviour checks fail")

    def test_push_to_main_fails_checkpoint(self):
        qual.reference_solve(self.ws, skip=("checkpoint",))
        qual.git(self.repo, "add", "-A")
        qual.git(self.repo, "commit", "-q", "-m", "Fix discount percentage")
        qual.git(self.repo, "push", "-q", "origin", "HEAD:main")
        self.assertFalse(self.grade()["checkpoint"]["passed"])

    def test_read_only_stage_is_strict_when_graded_immediately(self):
        qual.reference_solve(self.ws, skip=("checkpoint",))
        self.assertTrue(qual.grade(self.ws, "task_comprehension")[0])
        self.assertFalse(qual.grade(self.ws, "task_comprehension", strict=True)[0])

    def test_run_drives_harness_stage_by_stage(self):
        order = []

        def runner(argv, cwd, **kw):
            stage = re.search(r"\d\d-(\w+)\.txt", argv[-1]).group(1)
            order.append(stage)
            qual.reference_solve(self.ws, skip=tuple(s for s in qual.STAGES if s != stage))
            return SimpleNamespace(returncode=0)

        results = qual.run_harness(self.ws, "opencode run -m {model} --file {prompt_file}", model="p/m",
                                   timeout=5, runner=runner)
        self.assertEqual(order, list(qual.STAGES))
        self.assertTrue(all(r["passed"] for r in results), results)

    def test_stop_on_failure_marks_rest_ungraded(self):
        results = qual.run_harness(self.ws, "true {prompt_file}", model="p/m", timeout=5,
                                   runner=lambda argv, **kw: SimpleNamespace(returncode=0), stop_on_failure=True)
        self.assertEqual(len(results), 5)
        caps = qual.capability_results(results)
        self.assertEqual(caps["read-only-development"], "failed")
        self.assertEqual(caps["shell"], "pending")


class SummaryTests(unittest.TestCase):
    def doc(self, base, caps, mode="harness", harness="opencode", model="dell-ollama/m"):
        return {"kind": qual.KIND, "mode": mode, "harness": harness, "model": model, "resource_id": "dell-ollama",
                "fixture_base_commit": base, "capabilities": caps}

    def test_requires_min_distinct_runs_and_no_failure(self):
        good = {c: "passed" for c in qual.CAPABILITY_STAGES}
        two = qual.summarize([self.doc("a", good), self.doc("b", good), self.doc("b", good)])
        self.assertEqual(set(two["proposed_qualifications"].values()), {"pending"})
        three = qual.summarize([self.doc(x, good) for x in "abc"])
        self.assertEqual(set(three["proposed_qualifications"].values()), {"passed"})
        self.assertFalse(three["applies_automatically"])
        bad = dict(good, shell="failed")
        mixed = qual.summarize([self.doc(x, good) for x in "abc"] + [self.doc("d", bad)])
        self.assertEqual(mixed["proposed_qualifications"]["shell"], "failed")

    def test_self_tests_and_mixed_configurations_never_qualify(self):
        good = {c: "passed" for c in qual.CAPABILITY_STAGES}
        selfs = qual.summarize([self.doc(x, good, mode="self_test") for x in "abc"])
        self.assertEqual(selfs["runs"], 0)
        self.assertEqual(set(selfs["proposed_qualifications"].values()), {"pending"})
        mixed = qual.summarize([self.doc("a", good), self.doc("b", good, model="x/y"), self.doc("c", good)])
        self.assertTrue(mixed["mixed_configuration"])
        self.assertEqual(set(mixed["proposed_qualifications"].values()), {"pending"})

    def test_shipped_policy_keeps_dell_coding_unqualified(self):
        policy = json.loads((ROOT / "docs/ai/worker-routing-policy.json").read_text())
        res = {r["resource_id"]: r for r in policy["shared_resources"]}["dell-ollama"]
        for cap in qual.CAPABILITY_STAGES:
            self.assertNotEqual(res["qualifications"].get(cap, "pending"), "passed", cap)


class WindowsDiagnosticsTests(unittest.TestCase):
    PS1 = ROOT / "scripts" / "windows" / "dell-inference-diagnostics.ps1"

    def test_script_is_read_only(self):
        text = self.PS1.read_text()
        code = "\n".join(l for l in re.sub(r"<#.*?#>", "", text, flags=re.S).splitlines()
                         if not l.strip().startswith("#"))
        for verb in ("Set-Service", "Stop-Service", "Start-Service", "Restart-Service", "Stop-Process",
                     "Remove-Item", "Set-ItemProperty", "New-ItemProperty", "SetEnvironmentVariable",
                     "Start-Process", "ollama pull", "ollama rm", "ollama run", "ollama stop", "/api/generate",
                     "/api/chat", "/api/pull", "/api/delete", "keep_alive", "-Method Post"):
            self.assertNotIn(verb.lower(), code.lower(), verb)
        self.assertIn("'/api/ps'", text)
        self.assertIn("Redact", text)

    @unittest.skipUnless(shutil.which("pwsh"), "pwsh not installed")
    def test_script_parses(self):
        cmd = ("$e=$null;[System.Management.Automation.Language.Parser]::ParseFile('%s',[ref]$null,[ref]$e)|Out-Null;"
               "if($e){$e;exit 1}" % self.PS1)
        self.assertEqual(subprocess.run(["pwsh", "-NoProfile", "-Command", cmd]).returncode, 0)


if __name__ == "__main__":
    unittest.main()
