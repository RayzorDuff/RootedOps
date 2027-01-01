import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ai_worker_inventory.py"
SPEC = importlib.util.spec_from_file_location("inventory", SCRIPT)
inv = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(inv)


class InventoryTests(unittest.TestCase):
    def test_profiles(self):
        self.assertEqual(sum(map(len, inv.PROFILES.values())), 7)
        self.assertEqual(inv.PROFILES["ai-rooted"], ("codex", "antigravity", "claude"))

    def test_codex_two_windows_no_duplicates(self):
        bucket = {"primary": {"usedPercent": 2, "windowDurationMins": 300, "resetsAt": 1797635949},
                  "secondary": {"usedPercent": 80, "windowDurationMins": 10080}}
        state, groups = inv.codex_usage({"ordinaryUsageAllowed": True, "rateLimits": bucket,
                                        "rateLimitsByLimitId": {"codex": bucket}})
        self.assertEqual(state, "available")
        self.assertEqual(len(groups), 1)
        self.assertAlmostEqual(groups[0]["windows"][1]["remaining_fraction"], .2)
        self.assertIsNotNone(groups[0]["windows"][0]["reset_at"])
        self.assertIsNone(groups[0]["windows"][1]["reset_at"])

    def test_codex_free_quota_block(self):
        state, groups = inv.codex_usage({"ordinaryUsageAllowed": False, "rateLimits": {
            "primary": {"usedPercent": 100}, "rateLimitReachedType": "rate_limit_reached"}})
        self.assertEqual(state, "blocked")
        self.assertEqual(groups[0]["state"], "blocked")
        self.assertEqual(groups[0]["windows"][0]["remaining_fraction"], 0)

    def test_missing_codex_usage(self):
        self.assertEqual(inv.codex_usage({}), ("unknown", []))
        self.assertEqual(inv.codex_usage({"rateLimits": {"primary": {"usedPercent": -1}}})[0], "unknown")

    def test_antigravity_independent_groups(self):
        payload = {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [
            {"name": "Gemini", "buckets": [{"id": "weekly", "remaining_fraction": 0}]},
            {"name": "Other", "buckets": [{"id": "weekly", "remaining_fraction": .0101},
                                         {"id": "5h", "remaining_fraction": 1}]},
        ]}}}
        state, groups = inv.agy_usage(payload)
        self.assertEqual(state, "available")
        self.assertEqual(groups[0]["state"], "exhausted")
        self.assertEqual(groups[1]["state"], "available")
        self.assertEqual(groups[1]["windows"][0]["remaining_fraction"], .0101)
        self.assertIsNone(groups[1]["windows"][1]["reset_at"])

    def test_antigravity_malformed(self):
        self.assertEqual(inv.agy_usage({"status": "ERROR"}), ("unknown", []))
        self.assertEqual(inv.agy_usage({"status": "SUCCESS", "command": {"name": "usage"}}), ("unknown", []))

    def test_claude_quota_unknown(self):
        with patch.object(inv, "checked", return_value="2.1.345"), patch.object(
            inv, "run_native", return_value=(0, '{"loggedIn":true,"authMethod":"claude.ai","subscriptionType":"team"}')
        ):
            record = inv.collect("ai-rooted", "claude", {}, "/tmp")
        self.assertTrue(record["authenticated"])
        self.assertEqual(record["plan"], "team")
        self.assertEqual(record["quota_state"], "unknown")
        self.assertEqual(record["status"], "quota_unknown")
        self.assertEqual(record["quota_reason"], "team_allowance_query_not_supported")

    def test_routing_projection(self):
        record = inv.base_record("ai-rooted", "claude")
        record.update(email="private-identity", organization="private-org",
                      quota_domain="opaque", quota_reason="team_allowance_query_not_supported")
        snapshot = inv.routing_snapshot([record])
        self.assertEqual(snapshot["schema_version"], 1)
        row = snapshot["resources"][0]
        self.assertNotIn("email", row)
        self.assertNotIn("organization", row)
        self.assertEqual(row["quota_domain"], "opaque")
        self.assertEqual(row["quota_state"], "unknown")

    def test_self_rejects_non_worker(self):
        from types import SimpleNamespace
        with patch.object(inv.sys, "argv", ["inventory", "--self"]), patch.object(
            inv.pwd, "getpwuid", return_value=SimpleNamespace(pw_name="unconfigured")
        ), self.assertRaises(SystemExit):
            inv.main()

    def test_self_routes_without_sudo(self):
        from types import SimpleNamespace
        from contextlib import redirect_stdout
        import io
        record = inv.base_record("ai-rooted", "claude")
        with patch.object(inv.sys, "argv", ["inventory", "--self", "--routing"]), patch.object(
            inv.pwd, "getpwuid", return_value=SimpleNamespace(pw_name="ai-rooted")
        ), patch.object(inv, "local", return_value=[record]) as local, patch.object(
            inv.subprocess, "run"
        ) as run, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(inv.main(), 0)
        local.assert_called_once_with("ai-rooted")
        run.assert_not_called()
        self.assertIn('"schema_version": 1', out.getvalue())

    def test_no_inherited_api_key(self):
        with patch.dict(inv.os.environ, {"ANTHROPIC_API_KEY": "test-only", "OPENAI_API_KEY": "test-only"}):
            env = inv.native_environment("ai-rooted", "/home/ai-rooted")
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertNotIn("OPENAI_API_KEY", env)

    def test_failure_does_not_leak_error(self):
        with patch.object(inv, "checked", side_effect=RuntimeError("private diagnostic")):
            record = inv.collect("ai-rooted", "codex", {}, "/tmp")
        self.assertEqual(record["status"], "probe_failed")
        self.assertNotIn("private diagnostic", str(record))

    def test_quota_domain_does_not_expose_id(self):
        self.assertNotIn("fixture-id", inv.domain("codex", "fixture-id"))
        self.assertEqual(inv.domain("codex", "fixture-id"), inv.domain("codex", "fixture-id"))
        self.assertIsNone(inv.domain("codex", None))

    def write_key(self, home, data=b"k" * 64, mode=0o600):
        import os
        path = Path(home, inv.QUOTA_DOMAIN_KEY)
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
        os.chmod(path, mode)
        return path

    def key_for(self, home):
        import os
        import pwd
        me = pwd.getpwuid(os.geteuid()).pw_name
        return inv.quota_domain_key(me, home)

    def test_keyed_quota_domain_resists_guessing_and_still_correlates(self):
        import tempfile
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            self.assertEqual(self.key_for(a), (None, inv.UNKEYED_SCHEME))
            self.write_key(a)
            self.write_key(b)
            key_a, scheme_a = self.key_for(a)
            key_b, scheme_b = self.key_for(b)
        self.assertTrue(scheme_a.startswith("hmac-sha256:"))
        self.assertEqual(scheme_a, scheme_b)
        keyed = inv.domain("antigravity", "user@example.org", key=key_a)
        # One shared key: the same account correlates across worker accounts.
        self.assertEqual(keyed, inv.domain("antigravity", "user@example.org", key=key_b))
        # A guesser without the key cannot reproduce the identifier.
        self.assertNotEqual(keyed, inv.domain("antigravity", "user@example.org"))
        self.assertNotIn(key_a.decode(), scheme_a)

    def test_unsafe_key_disables_quota_domain(self):
        import os
        import tempfile
        for data, mode in ((b"k" * 64, 0o644), (b"short", 0o600)):
            with self.subTest(mode=oct(mode)), tempfile.TemporaryDirectory() as home:
                self.write_key(home, data, mode)
                self.assertEqual(self.key_for(home), (None, inv.INVALID_KEY_SCHEME))
        with tempfile.TemporaryDirectory() as home:
            real = Path(home, "real")
            real.write_bytes(b"k" * 64)
            os.chmod(real, 0o600)
            Path(home, inv.QUOTA_DOMAIN_KEY).parent.mkdir(parents=True)
            Path(home, inv.QUOTA_DOMAIN_KEY).symlink_to(real)
            self.assertEqual(self.key_for(home), (None, inv.INVALID_KEY_SCHEME))

    def test_routing_projection_carries_domain_scheme(self):
        row = dict(inv.base_record("ai-rooted", "codex"), quota_domain_scheme=inv.UNKEYED_SCHEME)
        self.assertEqual(inv.routing_snapshot([row])["resources"][0]["quota_domain_scheme"], inv.UNKEYED_SCHEME)

    def test_bad_reset(self):
        self.assertIsNone(inv.utc_reset("not-a-date"))
        self.assertIsNone(inv.utc_reset("2026-12-18T11:20:00"))
        self.assertTrue(inv.utc_reset("2026-12-18T18:20:00Z").endswith("+00:00"))


if __name__ == "__main__":
    unittest.main()
