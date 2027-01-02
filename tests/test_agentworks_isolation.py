"""Isolation rules without a server; the server and host behaviour is in agentworks_isolation_acceptance.py."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import types
from types import SimpleNamespace as NS
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "docker/omnigent/enforcement"))
import agentworks_chat as chat  # noqa: E402
import agentworks_isolation as checker  # noqa: E402
import rootedops_chat_lock as lock  # noqa: E402
import rootedops_isolation as isolation  # noqa: E402

OPERATOR, WORKER, OTHER = "operator@example.com", "ai-dank@example.com", "someone@example.com"
HOSTS = {"host_op": OPERATOR, "host_worker": WORKER}


class Permissions:
    def __init__(self):
        self.grants, self.admins, self.users = {}, {OPERATOR}, set()

    def grant(self, user, session, level, ensure_minimum=False):
        held = self.grants.setdefault(session, {})
        held[user] = max(level, held.get(user, 0)) if ensure_minimum else level
        return level

    def grant_if_absent(self, user, session, level):
        if user in self.grants.get(session, {}):
            return False
        self.grant(user, session, level)
        return True

    def ensure_user(self, user):
        self.users.add(user)

    def list_for_session(self, session, limit=100):
        return [NS(user_id=u, level=n) for u, n in self.grants.get(session, {}).items()], None

    def is_admin(self, user):
        return user in self.admins


def build(mode="enforce", manifest=None):
    policy = {"operators": (OPERATOR,), "workers": (WORKER,)}
    conversations, agents, permissions = {}, {}, Permissions()
    made = isolation.Isolation(
        mode, policy, conversation_store=NS(get_conversation=conversations.get), agent_store=NS(get=agents.get),
        permission_store=permissions, manifest=manifest,
        host_store=NS(get_host=lambda h: NS(user_id=HOSTS[h]) if h in HOSTS else None))
    agents["dev"] = NS(name="developer", session_id=None)
    agents["chat"] = NS(name="chat-ollama-dell", session_id=None)
    agents["own"] = NS(name="chat-ollama-dell", session_id="s1")  # a session's own bundle borrowing the name
    return made, conversations, permissions


def session(conversations, permissions, key, owner, host, agent="dev", parent=None, sub=None):
    conversations[key] = NS(id=key, agent_id=agent, host_id=host, parent_conversation_id=parent, sub_agent_name=sub)
    if owner:
        permissions.grant(owner, key, 4)


class Execution(unittest.TestCase):
    def test_tools_need_a_worker_owner_and_a_worker_host(self):
        made, conversations, permissions = build()
        session(conversations, permissions, "w", WORKER, "host_worker")
        session(conversations, permissions, "o", OPERATOR, "host_op")
        session(conversations, permissions, "w-on-op", WORKER, "host_op")
        session(conversations, permissions, "stranger", OTHER, "host_worker")
        self.assertIsNone(made.session_reason("w"))
        self.assertIn("belong to a worker", made.session_reason("o"))
        self.assertIn("host of a worker", made.session_reason("w-on-op"))
        self.assertIn("belong to a worker", made.session_reason("stranger"))
        self.assertIn("host of a worker", made.session_reason("w", "host_op"))
        self.assertIn("cannot be resolved", made.session_reason("missing"))

    def test_only_a_rendered_chat_agent_is_conversation_only(self):
        made, conversations, permissions = build(manifest={"agents": {"chat-ollama-dell": {}}})
        session(conversations, permissions, "c", OPERATOR, "host_op", agent="chat")
        session(conversations, permissions, "forged", OPERATOR, "host_op", agent="own")
        session(conversations, permissions, "child", None, "host_op", agent="chat", parent="c", sub="helper")
        self.assertIsNone(made.session_reason("c"))
        self.assertIsNotNone(made.session_reason("forged"))
        self.assertIsNotNone(made.session_reason("child"))
        without, conversations, permissions = build()  # no manifest: the name alone means nothing
        session(conversations, permissions, "c", OPERATOR, "host_op", agent="chat")
        self.assertIsNotNone(without.session_reason("c"))

    def test_a_sub_agent_follows_its_root(self):
        made, conversations, permissions = build()
        session(conversations, permissions, "w", WORKER, "host_worker")
        session(conversations, permissions, "child", None, "host_worker", parent="w", sub="helper")
        self.assertIsNone(made.session_reason("child"))

    def test_audit_reports_and_allows(self):
        made, conversations, permissions = build(mode="audit")
        session(conversations, permissions, "o", OPERATOR, "host_op")
        self.assertIsNone(made.check_session("o", "launch"))
        self.assertIsNone(made.refuse("x", "y"))

    def test_an_unexpected_failure_refuses(self):
        made, _, _ = build()
        made.conversations = NS(get_conversation=lambda key: 1 / 0)
        self.assertIn("check failed", made.check_session("o", "launch"))

    def test_creation_is_refused_early(self):
        made, _, _ = build(manifest={"agents": {"chat-ollama-dell": {}}})
        body = {"host_id": "host_op", "agent_id": "dev"}
        self.assertIsNotNone(made.create_reason(OPERATOR, body))
        self.assertIsNone(made.create_reason(OPERATOR, dict(body, agent_id="chat")))
        self.assertIsNone(made.create_reason(WORKER, dict(body, host_id="host_worker")))


class Runners(unittest.TestCase):
    """A runner's binding token stands for its session's owner, so it is held to the session's rules."""

    def setUp(self):
        self.made, self.conversations, self.permissions = build()
        session(self.conversations, self.permissions, "w", WORKER, "host_worker")
        session(self.conversations, self.permissions, "o", OPERATOR, "host_op")
        bound = {"mine": ["w"], "saved": ["o"], "mixed": ["w", "o"]}
        self.made.conversations.list_conversations_by_runner_id = \
            lambda runner: [self.conversations[k] for k in bound.get(runner, [])]
        self.live = {"host_worker"}
        self.made.hosts = NS(get_host=lambda h: NS(user_id=HOSTS[h], live=h in self.live) if h in HOSTS else None)
        stores = types.ModuleType("omnigent.stores.host_store")
        stores.host_is_live = lambda host: host.live
        patcher = mock.patch.dict(sys.modules, {"omnigent": types.ModuleType("omnigent"),
                                                "omnigent.stores": types.ModuleType("omnigent.stores"),
                                                "omnigent.stores.host_store": stores})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_only_an_eligible_session_on_a_connected_host(self):
        self.assertIsNone(self.made.check_runner("mine"))
        self.assertIn("worker identity", self.made.check_runner("saved"))
        self.assertIsNotNone(self.made.check_runner("mixed"))
        self.assertIsNone(self.made.check_runner("unbound"))  # upstream refuses a runner no session records
        self.live.clear()
        self.assertIn("not connected", self.made.check_runner("mine"))


class Requests(unittest.TestCase):
    def test_a_worker_cannot_change_access(self):
        made, _, permissions = build()
        for method, path in (("PUT", "/v1/sessions/s/permissions"), ("DELETE", "/v1/sessions/s/permissions/x"),
                             ("PUT", "/v1/gadgets/g/share-mode"), ("PUT", "/v1/sharing")):
            self.assertIn("who may see", made.request_reason(WORKER, method, path, None), path)
        self.assertIsNone(made.request_reason(WORKER, "GET", "/v1/sessions/s/permissions", None))
        self.assertIsNone(made.request_reason(OPERATOR, "PUT", "/v1/sessions/s/permissions", {"user_id": WORKER}))
        self.assertIsNotNone(made.request_reason(OPERATOR, "PUT", "/v1/sessions/s/permissions",
                                                 {"user_id": "__public__"}))
        permissions.admins.add(WORKER)
        self.assertIn("administrator", made.request_reason(WORKER, "GET", "/v1/sessions", None))

    def test_operator_gets_manage_on_what_a_worker_owns(self):
        made, _, permissions = build()
        isolation.patch_grants(permissions, {"isolation": made})
        permissions.grant(WORKER, "a", 4)
        permissions.grant_if_absent(WORKER, "b", 4)
        permissions.grant(OTHER, "c", 4)
        permissions.grant(WORKER, "d", 1)  # something shared with a worker is not the worker's
        self.assertEqual([permissions.grants[k].get(OPERATOR) for k in "abcd"], [3, 3, None, None])

    def test_audit_grants_nothing(self):
        made, _, permissions = build(mode="audit")
        isolation.patch_grants(permissions, {"isolation": made})
        permissions.grant(WORKER, "a", 4)
        self.assertNotIn(OPERATOR, permissions.grants["a"])


class Policy(unittest.TestCase):
    def load(self, **change):
        data = {"kind": isolation.KIND, "schema_version": 1, "operators": [OPERATOR], "workers": [WORKER], **change}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "p.json"
            path.write_text(json.dumps(data))
            return isolation.load_policy(path)

    def test_example_is_valid_and_unclear_policies_stop(self):
        isolation.load_policy(ROOT / "config/agentworks/isolation.example.json")
        for change in ({"workers": []}, {"workers": ["*"]}, {"workers": ["__public__"]},
                       {"workers": [OPERATOR.upper()]}, {"schema_version": 2}, {"extra": 1}, {"operators": "x"}):
            with self.assertRaises(ValueError, msg=str(change)):
                self.load(**change)
        self.assertRaises(ValueError, isolation.mode_of, {"ROOTEDOPS_ISOLATION": "on"})
        self.assertEqual(isolation.mode_of({}), "off")
        self.assertEqual(isolation.install({}), "off")


class Check(unittest.TestCase):
    POLICY = ROOT / "config/agentworks/isolation.example.json"

    def run_check(self, role, who):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = checker.main(["check", "--server", "http://127.0.0.1:1", "--role", role, "--policy",
                                 str(self.POLICY)], identify=lambda server, paths: who)
        return code, json.loads(out.getvalue())

    def test_a_worker_signed_in_as_the_operator_fails(self):
        code, report = self.run_check("worker", {"user_id": OPERATOR, "is_admin": True})
        self.assertEqual(code, 1)
        self.assertEqual(len(report["problems"]), 2)
        self.assertEqual(self.run_check("worker", {"user_id": WORKER, "is_admin": False})[0], 0)
        self.assertEqual(self.run_check("worker", {"user_id": OTHER, "is_admin": False})[0], 1)
        self.assertEqual(self.run_check("worker", {"user_id": None, "is_admin": False})[0], 1)

    def test_a_chat_account_holds_no_development_work(self):
        policy = isolation.load_policy(self.POLICY)
        operator = {"user_id": policy["operators"][0], "is_admin": True}
        self.assertEqual(checker.evaluate("chat", operator, policy,
                                          {"search_indexes": [], "development_workspaces": 0})[0], [])
        self.assertTrue(checker.evaluate("chat", operator, policy,
                                         {"search_indexes": [], "development_workspaces": 1})[0])


class Placement(unittest.TestCase):
    """A provider is offered only where it is configured."""

    def manifest(self, hosts, claude=("host_claude1",)):
        catalog = chat.load_catalog()
        specs, _ = chat.plan(catalog, ["claude", "ollama-dell"], {})
        texts = {s["name"]: json.dumps(s) for s in specs}
        return chat.manifest(specs, texts, catalog, ["/home/x/chat"], frozenset(), list(claude),
                             provider_hosts=hosts)

    def test_providers_are_bound_to_their_hosts(self):
        made = self.manifest({"ollama-dell": ["host_dell01"]})
        self.assertIsNone(lock.placement_refusal(made, "chat-ollama-dell", "dell01"))
        self.assertIn("chat host", lock.placement_refusal(made, "chat-ollama-dell", "host_claude1"))
        self.assertIsNone(lock.placement_refusal(made, "chat-claude", "host_claude1"))
        self.assertIsNotNone(lock.placement_refusal(made, "chat-claude", "host_dell01"))
        self.assertIsNotNone(lock.placement_refusal(made, "chat-withdrawn", "host_dell01"))
        self.assertIsNone(lock.placement_refusal(self.manifest(None), "chat-ollama-dell", "anything"))

    def test_claude_cannot_be_bound_to_an_unrestricted_host(self):
        self.assertRaises(chat.ChatError, self.manifest, {"claude": ["host_other1"]})
        self.assertRaises(chat.ChatError, chat.parse_provider_hosts, ["gemini=host_x1234"], ["claude"])
        self.assertEqual(chat.parse_provider_hosts(["claude=host_x1234"], ["claude"]), {"claude": ["host_x1234"]})


if __name__ == "__main__":
    unittest.main()
