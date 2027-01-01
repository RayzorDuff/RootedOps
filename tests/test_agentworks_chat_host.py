"""Chat activation: repeatable, confined to the chat account and exactly reversible (#368)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import agentworks_chat_host as host  # noqa: E402


def snapshot(directory):
    return {str(p.relative_to(directory)): p.read_text() for p in sorted(Path(directory).rglob("*"))
            if p.is_file() and "agentworks-chat/" not in str(p)}


class ChatHostTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.home = self.root / "home/ai-chat"
        (self.home / ".omnigent").mkdir(parents=True)
        (self.home / ".omnigent/config.yaml").write_text(
            "host:\n  host_id: abc123\nproviders:\n    dell:\n        kind: local\n")
        self.operator = self.root / "home/operator"
        self.checkout = self.operator / "release"
        (self.operator / ".config/rootedops").mkdir(parents=True)
        self.checkout.mkdir()
        self.env = self.checkout / ".env"
        self.env.write_text("KEEP=1\n")
        self.env.chmod(0o600)
        (self.operator / host.ROLLOUT).write_text(json.dumps({"compose_override_files": ["/x/launch.yml"]}))
        self.config = {"account": "ai-chat", "server": "https://omnigent.invalid",
                       "workspace": str(self.home / "agentworks-chat"), "scope": "rootedops",
                       "projects": ["RootedOps"], "disclose_private_history": True, "checkout": str(self.checkout)}

    def test_host_apply_is_repeatable_and_leaves_shared_gate_code_alone(self):
        shared = self.root / "usr/local/lib/rootedops/enforcement"
        shared.mkdir(parents=True)
        (shared / "sitecustomize.py").write_text("# running sessions use this\n")
        before = snapshot(self.root)
        machine = host.Host(self.config, self.root)
        self.assertEqual(machine.apply(memory=False)["host_id"], "abc123")
        once = snapshot(self.root)
        machine.apply(memory=False)
        self.assertEqual(snapshot(self.root), once)
        self.assertEqual((shared / "sitecustomize.py").read_text(), "# running sessions use this\n")
        self.assertTrue(host.same_code(ROOT / "docker/omnigent/enforcement", self.root / host.GATES))
        text = (self.home / ".omnigent/config.yaml").read_text()
        self.assertIn("providers:\n    claude-subscription:\n        kind: subscription\n", text)
        self.assertIn("    dell:\n        kind: local\n", text)
        machine.rollback()
        after = snapshot(self.root)
        self.assertEqual(after, before)
        self.assertFalse((self.root / host.GATES).exists())

    def test_a_time_zone_is_set_for_the_chat_host_only_when_named(self):
        host.Host(dict(self.config, timezone="America/Denver"), self.root).apply(memory=False)
        self.assertIn("Environment=TZ=America/Denver\n", (self.home / host.DROPIN).read_text())
        path = self.root / "chat.json"
        path.write_text(json.dumps(dict(self.config, timezone="Mars/Olympus")))
        with self.assertRaises(host.ActivationError):
            host.load_config(path)

    def test_rollback_keeps_later_changes_to_the_account_settings(self):
        machine = host.Host(self.config, self.root)
        machine.apply(memory=False)
        settings = self.home / ".omnigent/config.yaml"
        settings.write_text(settings.read_text() + "later: true\n")
        machine.rollback()
        self.assertEqual(settings.read_text(),
                         "host:\n  host_id: abc123\nproviders:\n    dell:\n        kind: local\nlater: true\n")

    def test_private_history_is_disclosed_only_when_approved(self):
        for approved, agents in ((False, ["chat-claude"]), (True, ["chat-claude", "chat-claude-rootedops"])):
            with self.subTest(approved=approved):
                config = dict(self.config, disclose_private_history=approved)
                host.Host(config, self.root).apply(memory=False)
                memory = json.loads((self.home / ".config/agentworks/memory.json").read_text())
                self.assertEqual(memory["scopes"]["rootedops"]["disclose_to"], ["claude"] if approved else [])
                self.assertEqual(memory["native_stores"], [])
                self.assertEqual(host.Server(config, self.root, self.operator).apply()["agents"], agents)

    def test_server_apply_is_repeatable_and_rollback_is_exact(self):
        host.Host(self.config, self.root).apply(memory=False)
        before = (self.env.read_text(), (self.operator / host.ROLLOUT).read_text())
        server = host.Server(self.config, self.root, self.operator)
        server.apply()
        once = (self.env.read_text(), (self.operator / host.ROLLOUT).read_text())
        server.apply()
        self.assertEqual((self.env.read_text(), (self.operator / host.ROLLOUT).read_text()), once)
        self.assertEqual(self.env.stat().st_mode & 0o777, 0o600)
        self.assertTrue(server.verify()["ok"])
        self.env.write_text(self.env.read_text() + "LATER=2\n")
        server.rollback()
        self.assertEqual(self.env.read_text(), before[0] + "LATER=2\n")
        self.assertEqual(json.loads((self.operator / host.ROLLOUT).read_text()), json.loads(before[1]))
        self.assertFalse((self.operator / "agentworks-chat-agents").exists())

    def test_pinned_agents_are_kept_or_activation_stops(self):
        host.Host(self.config, self.root).apply(memory=False)
        pinned = self.root / "pinned"
        self.env.write_text(f"OMNIGENT_AGENT_SPEC_DIR={pinned}\n")
        server = host.Server(self.config, self.root, self.operator)
        with self.assertRaises(host.ActivationError):
            server.apply()
        pinned.mkdir()
        (pinned / "server.env").write_text("OMNIGENT_BUILTIN_AGENT_DIRS=/etc/omnigent/agents/ro-claude-code\n")
        server.apply()
        self.assertIn("/etc/omnigent/agents/ro-claude-code:",
                      (self.operator / "agentworks-chat-agents/chat.env").read_text())

    def test_an_index_outside_the_named_projects_fails_verification(self):
        machine = host.Host(self.config, self.root)
        index = self.home / ".local/state/agentworks-memory/scopes/rootedops"
        index.mkdir(parents=True)
        for rows, expected in ((["RootedOps", "one"], True), (["Taxes", "two"], False)):
            (index / "built.json").write_text(json.dumps({"omnigent": [rows]}))
            self.assertEqual(machine.index_within_projects(), expected)


if __name__ == "__main__":
    unittest.main()
