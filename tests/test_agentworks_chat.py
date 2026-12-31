import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "docker/omnigent/enforcement"))
import agentworks_chat as chat  # noqa: E402
import agentworks_memory as memory  # noqa: E402
import rootedops_chat_lock as lock  # noqa: E402


class ChatAgentTests(unittest.TestCase):
    def setUp(self):
        self.catalog = chat.load_catalog()

    def test_agent_has_no_execution_tools_and_denies_every_tool_but_its_memory(self):
        spec = chat.spec(self.catalog["ollama-dell"], "rootedops")
        for key in ("os_env", "terminals"):
            self.assertNotIn(key, spec)
        self.assertFalse(spec["spawn"])
        self.assertFalse(any(spec["tool_groups"].values()))
        self.assertEqual(spec["executor"]["config"]["harness"], "openai-agents")
        self.assertEqual(spec["tools"]["memory"]["tools"], ["context_search"])
        expression = spec["guardrails"]["policies"]["deny_other_tools"]["function"]["arguments"]["expression"]
        self.assertIn('event.data.name != "memory__context_search"', expression)
        bare = chat.spec(self.catalog["groq"], None)
        self.assertNotIn("tools", bare)
        self.assertNotIn("context_search", json.dumps(bare["guardrails"]))

    def test_public_only_providers_never_get_private_history(self):
        specs, refused = chat.plan(self.catalog, ["gemini", "groq", "openrouter"], {"rootedops": "private"})
        self.assertEqual([s["name"] for s in specs], ["chat-gemini", "chat-groq", "chat-openrouter"])
        self.assertEqual(len(refused), 3)
        specs, refused = chat.plan(self.catalog, ["groq"], {"published": "public"})
        self.assertIn("chat-groq-published", [s["name"] for s in specs])
        with self.assertRaises(chat.ChatError):
            chat.plan(self.catalog, ["unknown"], {})
        self.assertEqual(chat.parse_scopes(["x"]), {"x": "private"})

    def test_render_keeps_pinned_agents_withdraws_old_ones_and_refuses_foreign_directories(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "chat"
            existing = "OMNIGENT_BUILTIN_AGENT_DIRS=/etc/omnigent/agents/ro-a.yaml:/etc/omnigent/chat-agents/chat-old\n"
            specs, _ = chat.plan(self.catalog, ["groq", "gemini"], {})
            chat.render(out, specs, existing)
            env = (out / "chat.env").read_text()
            self.assertIn("=/etc/omnigent/agents/ro-a.yaml:/etc/omnigent/chat-agents/chat-groq:", env)
            self.assertNotIn("chat-old", env)
            chat.render(out, specs[:1], existing)
            self.assertEqual(sorted(p.name for p in out.iterdir() if p.is_dir()), ["chat-groq"])
            foreign = Path(td) / "foreign"
            foreign.mkdir()
            (foreign / "keep").write_text("x")
            with self.assertRaises(chat.ChatError):
                chat.render(foreign, specs)

    def test_check_reports_why_a_provider_is_unusable(self):
        def lookup(name):
            return None if name == "groq-free" else ("https://example.invalid/v1", "k")

        def models(base_url, key):
            return ["models/gemini-3.8-flash"]

        rows = {r["id"]: r for r in chat.check(self.catalog, probe=True, lookup=lookup, models=models)}
        self.assertEqual(rows["gemini"]["state"], "reachable")
        self.assertIn("no openai-compatible provider", rows["groq"]["reason"])
        self.assertIn("does not list", rows["openrouter"]["reason"])


class Api:
    def __init__(self, sessions, items):
        self.sessions, self.items, self.reads = sessions, items, 0

    def call(self, method, path, body=None, query=None):
        assert method == "GET"
        if path == "/sessions":
            return {"data": self.sessions.get(query["project"], [])}
        self.reads += 1
        return {"data": self.items[path.split("/")[2]]}


def message(role, text):
    return {"type": "message", "role": role, "created_at": 1798700000, "content": [{"type": "input_text", "text": text}]}


class MemoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        environment = mock.patch.dict(os.environ, {"AGENTWORKS_MEMORY_HOME": str(self.base)})
        environment.start()
        self.addCleanup(environment.stop)
        self.paths = memory.Paths()

    def write_config(self, value, mode=0o600):
        self.paths.config.parent.mkdir(parents=True, exist_ok=True)
        self.paths.config.write_text(json.dumps(value))
        self.paths.config.chmod(mode)

    def test_configuration_needs_exact_projects_and_a_private_file(self):
        good = {"scopes": {"a": {"omnigent_projects": ["A"]}}}
        self.write_config(good)
        self.assertEqual(memory.load_config(self.paths)["native_stores"], list(memory.STORES))
        for bad, mode in ((good, 0o666), ({"scopes": {"a": {"omnigent_projects": ["*"]}}}, 0o600),
                          ({"scopes": {"A/..": {}}}, 0o600), ({"scopes": {"a": {"projects": []}}}, 0o600),
                          ({"scopes": {}}, 0o600), ({**good, "native_stores": ["gemini"]}, 0o600)):
            self.write_config(bad, mode)
            with self.assertRaises(memory.MemoryError_, msg=bad):
                memory.load_config(self.paths)

    def test_records_keep_provenance_drop_tools_redact_and_reuse_the_cache(self):
        secret = "ghp_" + "a" * 36
        sessions = {"A": [{"id": "conv1", "updated_at": 1, "title": "plan",
                           "labels": {"omnigent.import.source": "chatgpt"}}]}
        items = {"conv1": [message("user", f"use {secret}"), {"type": "function_call_output", "output": "x"},
                           message("assistant", "agreed")]}
        api = Api(sessions, items)
        cache = self.paths.state / "cache"
        found, fetched = memory.omnigent_records(api, ["A"], cache)
        self.assertEqual((fetched, len(found["A"])), (1, 2))
        text = found["A"][0]["text"]
        self.assertTrue(text.startswith("[Omnigent conv1 | project A | plan | imported from ChatGPT]\n"))
        self.assertNotIn(secret, text)
        self.assertEqual(memory.omnigent_records(api, ["A"], cache)[1], 0)
        sessions["A"][0]["updated_at"] = 2
        self.assertEqual(memory.omnigent_records(api, ["A"], cache)[1], 1)
        sessions["A"].clear()  # deleted or moved out of the project
        memory.omnigent_records(api, ["A"], cache)
        self.assertEqual(list(cache.glob("*.json")), [])

    def test_each_scope_is_built_only_from_its_projects_and_withdrawn_scopes_are_removed(self):
        native = [{"harness": "claude", "session_id": p, "project": p, "role": "user", "text": p, "time": "t"}
                  for p in ("work/a", "work/b")]
        built = {}
        config = {"native_stores": ["claude"], "scopes": {"a": {"native_projects": ["work/a"]},
                                                          "b": {"native_projects": ["work/b"]}}}
        stale = self.paths.scope("gone")
        stale.mkdir(parents=True)
        with mock.patch.object(memory, "native_records", return_value=native), \
                mock.patch.object(memory, "build_scope",
                                  side_effect=lambda paths, name, records: built.update({name: records})):
            report = memory.sync(self.paths, config)
        self.assertTrue(report["ok"], report)
        self.assertEqual({n: [r["project"] for r in v] for n, v in built.items()}, {"a": ["work/a"], "b": ["work/b"]})
        self.assertFalse(stale.exists())
        self.assertEqual((self.paths.state / "status.json").stat().st_mode & 0o777, 0o600)

    def test_a_failed_synchronisation_is_reported_and_keeps_the_old_index(self):
        config = {"native_stores": [], "scopes": {"a": {"omnigent_projects": ["A"]}}}
        report = memory.sync(self.paths, config)
        self.assertFalse(report["ok"])
        self.assertIn("server", report["error"])

    def test_the_search_server_environment_is_isolated_and_offline(self):
        with mock.patch.dict(os.environ, {"DEJA_NO_REDACT": "1"}):
            env = memory.deja_env(self.paths, self.base, self.base / "index", [])
        self.assertEqual(env["DEJA_OFFLINE"], "1")
        self.assertNotIn("DEJA_NO_REDACT", env)
        self.assertNotIn("DEJA_STORES", env)


class HarnessLockTests(unittest.TestCase):
    def test_only_chat_agents_are_locked_and_a_changed_server_fails_closed(self):
        class Refused(Exception):
            def __init__(self, message, code=None):
                super().__init__(message)

        errors = mock.Mock(ErrorCode=mock.Mock(), OmnigentError=Refused)
        module = mock.Mock(spec=[])
        with mock.patch.dict(sys.modules, {"omnigent": mock.Mock(), "omnigent.errors": errors}):
            with self.assertRaises(RuntimeError):
                lock._apply(module)
            module._validated_harness_override = lambda value, agent: value
            module._validated_harness_override_executor_type = lambda agent: None
            lock._apply(module)
            chat_agent, worker = mock.Mock(), mock.Mock()
            chat_agent.name, worker.name = "chat-groq", "ro-codex"
            self.assertEqual(module._validated_harness_override("codex", worker), "codex")
            self.assertIsNone(module._validated_harness_override(None, chat_agent))
            with self.assertRaises(Refused):
                module._validated_harness_override("codex", chat_agent)
            with self.assertRaises(Refused):
                module._validated_harness_override_executor_type(chat_agent)
        self.assertFalse(lock.install({}))


if __name__ == "__main__":
    unittest.main()
