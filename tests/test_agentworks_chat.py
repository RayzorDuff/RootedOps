import asyncio
import datetime
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "docker/omnigent/enforcement"))
import agentworks_chat as chat  # noqa: E402
import agentworks_memory as memory  # noqa: E402
import rootedops_authz as authz  # noqa: E402
import rootedops_chat_claude as claude  # noqa: E402
import rootedops_host_gate as host_gate  # noqa: E402
import rootedops_chat_lock as lock  # noqa: E402


class LocalTimeTests(unittest.TestCase):
    def test_each_prompt_gets_the_chat_hosts_local_date_time_and_zone(self):
        zone = datetime.timezone(datetime.timedelta(hours=-7))
        moment = datetime.datetime(2026, 12, 31, 17, 57, tzinfo=zone)
        with mock.patch.dict(os.environ, {"TZ": "America/Denver"}):
            self.assertIn("Thursday, 2026-12-31 17:57 (America/Denver, UTC-0700)", claude.time_context(moment))
        kept = object()
        options = types.SimpleNamespace(hooks={"UserPromptSubmit": [kept]})
        claude.add_time_hook(types.SimpleNamespace(HookMatcher=lambda hooks: hooks), options)
        first, (added,) = options.hooks["UserPromptSubmit"]
        self.assertIs(first, kept)
        context = asyncio.run(added({}, None, None))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("current local date and time", context)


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

    def test_hosted_providers_get_private_history_only_with_explicit_approval(self):
        specs, refused = chat.plan(self.catalog, ["gemini", "groq", "openrouter"], {"rootedops": "private"})
        self.assertEqual([s["name"] for s in specs], ["chat-gemini", "chat-groq", "chat-openrouter"])
        self.assertEqual(len(refused), 3)
        approved = chat.plan(self.catalog, ["groq"], {"rootedops": "private"}, frozenset({"groq:rootedops"}))[0]
        self.assertEqual(approved[-1]["tools"]["memory"]["args"], ["serve", "rootedops", "--for", "groq"])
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
            chat.render(out, specs, self.catalog, ["/srv/chat"], existing)
            env = (out / "chat.env").read_text()
            self.assertIn("=/etc/omnigent/agents/ro-a.yaml:/etc/omnigent/chat-agents/chat-groq:", env)
            self.assertNotIn("chat-old", env)
            chat.render(out, specs[:1], self.catalog, ["/srv/chat"], existing)
            self.assertEqual(sorted(p.name for p in out.iterdir() if p.is_dir()), ["chat-groq"])
            foreign = Path(td) / "foreign"
            foreign.mkdir()
            (foreign / "keep").write_text("x")
            with self.assertRaises(chat.ChatError):
                chat.render(foreign, specs, self.catalog, ["/srv/chat"])
            for folders in ([], ["/"], ["chat"], ["/srv/chat/../x"]):
                with self.assertRaises(chat.ChatError):
                    chat.render(out, specs, self.catalog, folders)
            claude_specs = chat.plan(self.catalog, ["claude"], {})[0]
            with self.assertRaises(chat.ChatError):
                chat.render(out, claude_specs, self.catalog, ["/srv/chat"])
            chat.render(out, claude_specs, self.catalog, ["/srv/chat"], claude_hosts=["h1"])
            entry = json.loads((out / "chat-manifest.json").read_text())["agents"]["chat-claude"]
            self.assertEqual((entry["harness"], entry["host_ids"]), ("claude-sdk", ["h1"]))

    def test_check_reports_why_a_provider_is_unusable(self):
        def lookup(name):
            return None if name == "groq-free" else ("https://example.invalid/v1", "k")

        def models(base_url, key):
            return ["models/gemini-3.8-flash"]

        rows = {r["id"]: r for r in chat.check(self.catalog, probe=True, lookup=lookup, models=models)}
        self.assertEqual(rows["gemini"]["state"], "authenticated")
        self.assertIn("no usable provider", rows["groq"]["reason"])
        self.assertIn("not this account", rows["claude"]["reason"])
        self.assertIn("does not list", rows["openrouter"]["reason"])
        logged = chat.check(self.catalog, probe=True, lookup=lambda name: ("subscription:claude", ""),
                            models=models, logged_in=lambda: True)
        self.assertEqual(next(r for r in logged if r["id"] == "claude")["state"], "authenticated")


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
                                  side_effect=lambda paths, name, records, sources: built.update({name: records})):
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


class SearchSafetyTests(unittest.TestCase):
    """A search never reads an index that still holds deleted or moved conversations."""

    setUp, write_config = MemoryTests.setUp, MemoryTests.write_config
    config = {"server": "http://127.0.0.1:1", "native_stores": [],
              "scopes": {"a": {"omnigent_projects": ["A"], "disclose_to": ["ollama-dell"]}}}

    def index(self):
        target = self.paths.scope("a")
        target.mkdir(parents=True)
        (target / "built.json").write_text(json.dumps(
            {"built_at": 4e12, "omnigent": [["A", "conv1", 1, "plan"]], "files": []}))
        return target

    def test_an_unlisted_consumer_is_refused(self):
        self.write_config(self.config)
        with self.assertRaisesRegex(memory.MemoryError_, "disclose_to"):
            memory.serve(self.paths, "a", "groq")

    def test_a_deleted_conversation_forces_a_rebuild_or_removes_the_index(self):
        target = self.index()
        with mock.patch.object(memory, "membership", return_value={("A", "conv1"): [1, "plan"]}), \
                mock.patch.object(memory, "sync") as sync:
            self.assertEqual(memory.refresh(self.paths, self.config, "a"), 4e12)
        sync.assert_not_called()
        for changed in ([2, "plan"], [1, "renamed"]):
            with mock.patch.object(memory, "membership", return_value={("A", "conv1"): changed}), \
                    mock.patch.object(memory, "sync", return_value={"ok": False, "error": "offline"}) as sync:
                self.assertEqual(memory.refresh(self.paths, self.config, "a"), 4e12)  # nothing was deleted
            sync.assert_called_once()
        self.assertTrue(target.exists())
        with mock.patch.object(memory, "membership", return_value={}), \
                mock.patch.object(memory, "sync", return_value={"ok": False, "error": "offline"}):
            with self.assertRaisesRegex(memory.MemoryError_, "offline"):
                memory.refresh(self.paths, self.config, "a")
        self.assertFalse(target.exists())


class RenewalTests(unittest.TestCase):
    """An expired Omnigent login is renewed by Omnigent's own refresh, or nothing is searched."""

    setUp = MemoryTests.setUp
    server = "https://omnigent.example.invalid"

    def login(self, **record):
        folder = self.paths.home / ".omnigent"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "auth_tokens.json").write_text(json.dumps({self.server: dict(
            {"token": "synthetic-old", "expires_at": 1}, **record)}))

    def python(self, script):
        """Stands in for the Omnigent virtualenv's interpreter."""
        path = self.paths.home / "python"
        path.write_text("#!/bin/sh\n" + script + "\n")
        path.chmod(0o755)
        patched = mock.patch.dict(os.environ, {"AGENTWORKS_MEMORY_OMNIGENT_PYTHON": str(path),
                                              "OMNIGENT_REMOTE_AUTH_TOKEN": "", "OMNIGENT_DATA_DIR": ""})
        patched.start()
        self.addCleanup(patched.stop)

    def test_renews_with_a_refresh_grant_and_otherwise_asks_for_a_sign_in(self):
        self.login(refresh_token="synthetic-grant")
        self.python('printf synthetic-new')
        self.assertEqual(memory.token_for(self.server, self.paths), "synthetic-new")
        for script in ('printf ""', "exit 1"):  # grant refused or revoked; identity provider or server unavailable
            self.python(script)
            with self.assertRaisesRegex(memory.MemoryError_, "omnigent login"):
                memory.token_for(self.server, self.paths)
        self.login()  # the server issued no grant: nothing is run
        self.python('printf synthetic-new')
        with self.assertRaisesRegex(memory.MemoryError_, "omnigent login"):
            memory.token_for(self.server, self.paths)

    def test_only_this_accounts_own_conversations_are_listed(self):
        asked = []
        api = types.SimpleNamespace(call=lambda method, path, body=None, query=None: asked.append(query) or {"data": []})
        memory.membership(api, ["A"])
        memory.omnigent_records(api, ["A"], self.paths.state / "cache")
        self.assertEqual([q["visibility"] for q in asked], ["mine", "mine"])


class ConversationPolicyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        (self.folder / "config.yaml").write_text("{}")
        self.manifest = {"workspaces": ["/srv/chat"], "agents": {"chat-x": {
            "config_sha256": hashlib.sha256(b"{}").hexdigest(), "harness": "openai-agents", "models": ["m"],
            "tools": ["memory__context_search"]}}}
        self.facts = {"agent": mock.Mock(session_id=None), "loaded": mock.Mock(workdir=self.folder),
                      "conv": mock.Mock(parent_conversation_id=None, sub_agent_name=None, terminal_launch_args=None),
                      "harness": "openai-agents", "model": "m", "workspace": "/srv/chat", "host_id": "h1"}
        self.facts["agent"].name = "chat-x"

    def refused(self, **change):
        with self.assertRaises(authz.Refused, msg=change) as caught:
            lock.check_session(self.manifest, **{**self.facts, **change})
        return caught.exception.message

    def test_only_the_exact_rendered_agent_in_a_chat_folder_is_a_conversation(self):
        self.assertEqual(lock.check_session(self.manifest, **self.facts), "chat:chat-x")
        self.refused(harness="claude-native")
        self.refused(model="paid-model")
        self.refused(workspace="/home/someone/repository")
        self.refused(agent=mock.Mock(session_id="conv1"))
        self.refused(conv=mock.Mock(parent_conversation_id="p", sub_agent_name=None, terminal_launch_args=None))
        self.refused(conv=mock.Mock(parent_conversation_id=None, sub_agent_name=None,
                                    terminal_launch_args=["--dangerously-skip-permissions"]))
        (self.folder / "extra.py").write_text("x")
        self.refused()
        (self.folder / "extra.py").unlink()
        (self.folder / "config.yaml").write_text("{ }")
        self.refused()
        (self.folder / "config.yaml").write_text("{}")
        self.manifest["agents"]["chat-x"]["host_ids"] = ["h2"]
        self.assertIn("prepared", self.refused())

    def test_only_conversation_requests_reach_the_runner(self):
        def why(method, path, body=None):
            return lock.request_refusal(self.manifest, "chat-x", method, path, lambda: body)

        self.assertIsNone(why("POST", "/events", {"type": "message"}))
        self.assertIsNone(why("GET", "/resources/environments"))
        self.assertIsNone(why("POST", "/mcp/execute", {"method": "tools/call",
                                                       "params": {"name": "memory__context_search"}}))
        for path, body in (("/events", {"type": "terminal_command"}), ("/events", {"type": "slash_command"}),
                           ("/mcp/execute", {"method": "tools/call", "params": {"name": "sys_os_shell"}}),
                           ("/resources/terminals", {}), ("/resources/environments/default/shell", {}),
                           ("/resources/github/merge", {}), ("/events", None), (None, {})):
            self.assertIsNotNone(why("POST", path, body), (path, body))
        self.assertIsNotNone(why("PUT", "/resources/environments/default/filesystem/x", {}))

    def test_the_claude_restriction_and_host_admission_apply_only_to_the_chat_folder(self):
        folder = os.path.realpath(self.folder)
        self.assertIsNone(claude.offered_tools(folder, folder))  # no chat folder named for the account
        named = Path(folder) / claude.HOST_CONFIG
        named.parent.mkdir(parents=True)
        named.write_text(json.dumps({"workspace": folder}))
        named.chmod(0o600)
        self.assertEqual(claude.offered_tools(folder, folder), [])
        self.assertIsNone(claude.offered_tools("/tmp", folder))
        spawn = lambda **change: host_gate.chat_spawn({"PATH": "/usr/bin", "HOME": folder}, **{
            "workspace": folder, "harness": "openai-agents", "inference_config": None, "session_env": None,
            **change})
        self.assertTrue(spawn())
        self.assertFalse(spawn(harness="claude-native"))
        self.assertFalse(spawn(workspace="/tmp"))
        self.assertFalse(spawn(session_env={"A": "b"}))
        named.chmod(0o666)
        with self.assertRaises(ValueError):
            spawn()
        named.chmod(0o600)
        with self.assertRaises(authz.Refused):
            host_gate.chat_spawn({"ANTHROPIC_API_KEY": "x", "HOME": folder}, workspace=folder, harness="claude-sdk",
                                 inference_config=None, session_env=None)


class WebSearchTests(unittest.TestCase):
    """A separate agent with the provider's web search and nothing else, in a folder of its own."""

    def setUp(self):
        self.catalog = chat.load_catalog()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(os.path.realpath(temporary.name))

    def test_one_tool_no_history_and_only_for_a_qualified_harness(self):
        spec = chat.spec(self.catalog["claude"], None, web=True)
        self.assertEqual(spec["name"], "chat-claude-web")
        for key in ("os_env", "terminals", "tools"):
            self.assertNotIn(key, spec)
        expression = spec["guardrails"]["policies"]["deny_other_tools"]["function"]["arguments"]["expression"]
        self.assertIn('event.data.name != "WebSearch"', expression)
        self.assertNotIn("WebFetch", json.dumps(spec))
        for entry, scope in ((self.catalog["groq"], None), (self.catalog["claude"], "rootedops")):
            with self.assertRaises(chat.ChatError):
                chat.spec(entry, scope, web=True)
        with self.assertRaises(chat.ChatError):
            chat.parse_scopes(["web"])  # would take the web agent's name

    def test_each_agent_is_admitted_only_in_its_own_folder(self):
        plain, web = str(self.base / "chat"), str(self.base / "web")
        specs, _ = chat.plan(self.catalog, ["claude"], {}, web=("claude",))
        out = self.base / "agents"
        with self.assertRaises(chat.ChatError):
            chat.render(out, specs, self.catalog, [plain], claude_hosts=["host_a"])  # no web folder named
        with self.assertRaises(chat.ChatError):
            chat.render(out, specs, self.catalog, [plain], claude_hosts=["host_a"], web_workspaces=[plain])
        chat.render(out, specs, self.catalog, [plain], claude_hosts=["host_a"], web_workspaces=[web])
        manifest = lock.load_manifest({"ROOTEDOPS_CHAT_MANIFEST": str(out / chat.MANIFEST)})
        self.assertEqual(manifest["workspaces"], [plain])
        for name, right, wrong in (("chat-claude-web", web, plain), ("chat-claude", plain, web)):
            agent = types.SimpleNamespace(name=name, session_id=None)
            loaded = types.SimpleNamespace(workdir=str(out / name))
            conv = types.SimpleNamespace(parent_conversation_id=None, sub_agent_name=None, terminal_launch_args=None)
            check = lambda folder: lock.check_session(manifest, agent=agent, loaded=loaded, conv=conv,
                                                      harness="claude-sdk", model="claude-haiku-5-5",
                                                      workspace=folder, host_id="host_a")
            self.assertEqual(check(right), "chat:" + name)
            with self.assertRaises(authz.Refused):
                check(wrong)

    def test_the_host_gives_only_web_search_in_the_web_folder(self):
        config = self.base / ".config/agentworks"
        config.mkdir(parents=True)
        plain, web = str(self.base / "chat"), str(self.base / "web")
        for folder in (plain, web):
            Path(folder).mkdir()
        file = config / "chat-host.json"
        file.write_text(json.dumps({"workspace": plain, "web_workspace": web}))
        file.chmod(0o600)
        home = str(self.base)
        self.assertEqual(claude.offered_tools(web, home), ["WebSearch"])
        self.assertEqual(claude.offered_tools(plain, home), [])
        spawn = lambda workspace, harness: host_gate.chat_spawn(
            {"PATH": "/usr/bin", "HOME": home}, workspace=workspace, harness=harness, inference_config=None,
            session_env=None)
        self.assertTrue(spawn(web, "claude-sdk"))
        self.assertFalse(spawn(web, "openai-agents"))
        file.write_text(json.dumps({"workspace": plain, "web_workspace": plain}))
        with self.assertRaises(ValueError):
            claude.offered_tools(plain, home)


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
