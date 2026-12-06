"""Regression coverage for bounded OpenCode tool execution and gateway errors."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from mac_ai.hosted import (parse_events, parse_partial_events, summarize_partial_events,
                           successful_response_failure)
from mac_ai.local_gateway import GATEWAY_PATH, LocalInferenceGateway
from mac_ai.ollama_local import local_failure_category
from mac_ai.runtime import category, macho_runtime_dependencies, stage_ripgrep
from mac_ai.schema import ContractError
from mac_ai.safety import ripgrep_probe_commands, sandbox_command


class ObservedOrgWorksFailureTests(unittest.TestCase):
    def test_five_search_failures_read_success_then_413_is_context_not_auth(self):
        events = []
        for index in range(5):
            events.append({"type":"tool_use","sessionID":"session-1","part":{
                "tool":"grep","state":{"status":"error"},"callID":f"call-{index}"}})
        events.extend([
            {"type":"tool_use","sessionID":"session-1","part":{"tool":"read","state":{"status":"completed"}}},
            {"type":"text","sessionID":"session-1","part":{"text":"Partial read only; no completed analysis."}},
            {"type":"error","sessionID":"session-1","error":{"status":413,"data":{
                "code":"context_limit_exceeded","message":"RootedOps local gateway rejected rendered context"}}},
        ])
        stdout = "\n".join(json.dumps(item) for item in events).encode()
        sid, counts = parse_partial_events(stdout)
        partial = summarize_partial_events(stdout)
        self.assertEqual(sid, "session-1")
        self.assertEqual(counts, {"attempted":6,"succeeded":1,"failed":5,"denied":0})
        self.assertEqual([item["status"] for item in partial["tools"]], ["error"] * 5 + ["completed"])
        self.assertIn("Partial read only", partial["text"])
        self.assertEqual(local_failure_category(stdout, b"prior 401-like unrelated log"), "context_limit_exceeded")
        self.assertEqual(category(stdout, b"401 unauthorized appeared in an unrelated previous diagnostic"),
                         "context_limit_exceeded")

    def test_nested_gateway_body_code_precedes_authentication_heuristics(self):
        event = {"type":"error","error":{"response":{"status":413,"body":json.dumps({
            "error":{"type":"rootedops_local_gateway","code":"context_limit_exceeded"}})}}}
        self.assertEqual(local_failure_category(json.dumps(event).encode(), b"401"), "context_limit_exceeded")

    def test_exit_zero_denied_actions_and_empty_response_are_not_success(self):
        self.assertEqual(successful_response_failure(["partial"],
            {"attempted": 1, "succeeded": 0, "failed": 0, "denied": 1}), "sandbox-denied-action")
        self.assertEqual(successful_response_failure(["partial"],
            {"attempted": 1, "succeeded": 0, "failed": 1, "denied": 0}), "tool-execution-failed")
        self.assertEqual(successful_response_failure(["  "],
            {"attempted": 0, "succeeded": 0, "failed": 0, "denied": 0}), "empty-response")
        events = (b'{"type":"tool_use","sessionID":"s","part":{"tool":"read",'
                  b'"state":{"status":"denied"}}}\n'
                  b'{"type":"step_finish","sessionID":"s","part":{"reason":"stop"}}\n')
        messages, _session, counts = parse_events(events, allow_tools=True)
        self.assertEqual(messages, [])
        self.assertEqual(counts, {"attempted":1,"succeeded":0,"failed":0,"denied":1})

    def test_context_budget_counts_tools_history_and_reserved_output_before_forward(self):
        forwarded = []
        gateway = LocalInferenceGateway("local-model", "a" * 64, context_tokens=1024,
            max_output_tokens=256, timeout_seconds=10, verify_model=lambda _model: "a" * 64,
            forward=lambda body, _timeout: forwarded.append(body) or
                (200, {"content-type":"application/json"},
                 json.dumps({"model":"local-model","choices":[]}).encode()))
        request = {"model":"local-model","messages":[{"role":"user","content":"x" * 700}],
                   "tools":[{"type":"function","function":{"name":"search","description":"y" * 250}}],
                   "max_tokens":256}
        status, _headers, body = gateway.dispatch(GATEWAY_PATH,
            {"authorization":"Bearer " + gateway.token,"content-type":"application/json"},
            json.dumps(request).encode())
        payload=json.loads(body)
        self.assertEqual(status,413)
        self.assertEqual(payload["error"]["code"],"context_limit_exceeded")
        self.assertGreater(payload["error"]["details"]["input_bytes_upper_bound"] + 256,1024)
        self.assertEqual(payload["error"]["details"]["output_tokens_reserved"],256)
        self.assertEqual(forwarded,[])
        self.assertNotIn("x" * 100,payload["error"].get("message",""))


class RipgrepSandboxTests(unittest.TestCase):
    def test_ripgrep_is_versioned_hashed_and_staged_inside_private_run(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            run, work = root / "run", root / "work"
            (run / "state").mkdir(parents=True, mode=0o700)
            work.mkdir(mode=0o700)
            source = root / "rg"
            source.write_text("#!/bin/sh\nprintf 'ripgrep 15.2.0\\n'\n")
            source.chmod(0o700)
            staged = stage_ripgrep(run, which=lambda _name: str(source), dependency_resolver=lambda _binary, **_kw: [])
            copied = Path(staged["path"])
            self.assertTrue(copied.is_file())
            self.assertEqual(staged["version"], "ripgrep 15.2.0")
            self.assertEqual(staged["sha256"], hashlib.sha256(source.read_bytes()).hexdigest())
            self.assertEqual(copied.read_bytes(), source.read_bytes())
            self.assertEqual(copied.stat().st_mode & 0o777, 0o700)
            self.assertEqual(staged["dependencies"], [])

    def test_native_qualification_targets_nested_glob_and_grep(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            binary = root / "run/runtime/tool-bin/rg"
            binary.parent.mkdir(parents=True, mode=0o700)
            binary.write_text("fixture")
            commands = ripgrep_probe_commands(root / "workspace", str(binary))
            self.assertEqual([item[0] for item in commands],
                             ["ripgrep-glob-files", "ripgrep-grep-nested", "ripgrep-read-nested"])
            self.assertTrue(all(item[2] for item in commands))
            self.assertIn("PATH=", commands[0][1])
            self.assertIn("native-rg-probe", commands[1][1])
            self.assertIn(str(binary), commands[1][1])

    def test_sandbox_allows_only_the_staged_rg_executable(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            run, work, rg = root / "run", root / "work", root / "run/state/rg"
            (run / "state").mkdir(parents=True, mode=0o700)
            work.mkdir(mode=0o700)
            rg.write_text("fixture")
            rg.chmod(0o700)
            with patch("mac_ai.safety.os.access", return_value=True), \
                 patch("mac_ai.safety.python_executables", return_value=(Path("/usr/bin/python3"), Path("/usr/bin/python3"))):
                command = sandbox_command("/usr/bin/opencode", run, work, tools=True, rg_binary=str(rg))
            profile = command[command.index("-p") + 1]
            self.assertIn('(allow process-exec (literal (param "RG_BINARY")))', profile)
            self.assertNotIn('(allow process-exec (subpath "/opt/homebrew")', profile)
            self.assertIn(f"RG_BINARY={rg}", command)

    def test_verified_macho_dependency_closure_includes_exact_load_and_canonical_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cellar = root / "Cellar"
            executable = root / "rg"
            library = cellar / "pcre2/10.49/lib/libpcre2-8.0.dylib"
            transitive = cellar / "dependency/1.0/lib/libdependency.dylib"
            library.parent.mkdir(parents=True)
            transitive.parent.mkdir(parents=True)
            executable.write_bytes(b"synthetic executable")
            library.write_bytes(b"synthetic dylib")
            transitive.write_bytes(b"synthetic transitive dylib")
            executable.chmod(0o700)
            library.chmod(0o444)
            transitive.chmod(0o444)
            alias = root / "opt/pcre2/lib/libpcre2-8.0.dylib"
            alias.parent.mkdir(parents=True)
            alias.symlink_to(library)
            executable_resolved = executable.resolve()
            library_resolved = library.resolve()
            transitive_resolved = transitive.resolve()

            def fake_otool(argv, **_kwargs):
                target = argv[-1]
                if target == str(executable_resolved):
                    output = (f"{target}:\n\t{alias} (compatibility version 17.0.0, current version 17.1.0)\n"
                              "\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0, current version 1356.0.0)\n")
                elif target == str(library_resolved):
                    output = (f"{target}:\n"
                              f"\t{transitive_resolved} (compatibility version 1.0.0, current version 1.0.0)\n"
                              "\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0, current version 1356.0.0)\n")
                elif target == str(transitive_resolved):
                    output = (f"{target}:\n"
                              "\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0, current version 1356.0.0)\n")
                else:
                    return subprocess.CompletedProcess(argv, 1, b"", b"missing")
                return subprocess.CompletedProcess(argv, 0, output.encode(), b"")

            with patch("mac_ai.runtime.sys.platform", "darwin"):
                dependencies = macho_runtime_dependencies(executable, runner=fake_otool, trusted_roots=(cellar,))
            self.assertEqual({item["path"] for item in dependencies},
                             {str(library_resolved), str(transitive_resolved)})
            direct = next(item for item in dependencies if item["path"] == str(library_resolved))
            transitive_record = next(item for item in dependencies if item["path"] == str(transitive_resolved))
            self.assertIn(str(alias), direct["load_paths"])
            self.assertEqual(direct["sha256"], hashlib.sha256(library_resolved.read_bytes()).hexdigest())
            self.assertEqual(transitive_record["sha256"], hashlib.sha256(transitive_resolved.read_bytes()).hexdigest())

            run = root / "run"
            work = root / "work"
            (run / "state").mkdir(parents=True)
            work.mkdir()
            rg = run / "rg"
            rg.write_bytes(b"synthetic rg")
            rg.chmod(0o700)
            with patch("mac_ai.safety.os.access", return_value=True), \
                 patch("mac_ai.safety.python_executables", return_value=(Path("/usr/bin/python3"), Path("/usr/bin/python3"))):
                command = sandbox_command("/usr/bin/opencode", run, work, tools=True, rg_binary=str(rg),
                    rg_dependencies=dependencies, rg_dependency_roots=(cellar,))
            profile = command[command.index("-p") + 1]
            self.assertTrue(any(str(alias) in argument for argument in command))
            self.assertTrue(any(str(library_resolved) in argument for argument in command))
            self.assertTrue(any(str(transitive_resolved) in argument for argument in command))
            self.assertEqual(profile.count('(allow file-read-data (literal (param "RG_DEP_'), 3)
            self.assertNotIn('(subpath "/opt/homebrew/opt")', profile)
            transitive_resolved.chmod(0o644)
            transitive_resolved.write_bytes(b"replaced after qualification")
            with patch("mac_ai.safety.os.access", return_value=True), \
                 patch("mac_ai.safety.python_executables", return_value=(Path("/usr/bin/python3"), Path("/usr/bin/python3"))), \
                 self.assertRaisesRegex(ContractError, "changed after qualification"):
                sandbox_command("/usr/bin/opencode", run, work, tools=True, rg_binary=str(rg),
                    rg_dependencies=dependencies, rg_dependency_roots=(cellar,))

    def test_missing_macho_dependency_fails_closed_with_specific_path(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            binary = root / "rg"
            binary.write_bytes(b"fixture")
            missing = root / "Cellar/pcre2/lib/libpcre2.dylib"
            output = f"{binary}:\n\t{missing} (compatibility version 1.0.0, current version 1.0.0)\n"
            runner = lambda _argv, **_kwargs: subprocess.CompletedProcess(_argv, 0, output.encode(), b"")
            with patch("mac_ai.runtime.sys.platform", "darwin"), \
                 self.assertRaisesRegex(ContractError, "runtime dependency is missing") as caught:
                macho_runtime_dependencies(binary, runner=runner, trusted_roots=(root / "Cellar",))
            self.assertIn(str(missing), str(caught.exception))

    @unittest.skipUnless(sys.platform == "darwin", "Native macOS sandbox is required")
    def test_native_homebrew_ripgrep_dependency_closure_and_nested_glob_grep_read(self):
        from mac_ai.safety import qualify_ripgrep_sandbox
        with tempfile.TemporaryDirectory(prefix="rootedops-native-rg-test-") as temp:
            run = Path(temp).resolve()
            work = run / "workspace"
            (run / "state").mkdir(mode=0o700)
            work.mkdir(mode=0o700)
            staged = stage_ripgrep(run)
            self.assertTrue(staged["dependencies"])
            try:
                checks = qualify_ripgrep_sandbox(run, work, staged["path"], staged["dependencies"])
            except ContractError as exc:
                if "sandbox_apply: Operation not permitted" in str(exc):
                    self.skipTest("Execution host denies native sandbox creation")
                raise
            self.assertEqual(checks, ["ripgrep-glob-files", "ripgrep-grep-nested", "ripgrep-read-nested"])


if __name__ == "__main__":
    unittest.main()
