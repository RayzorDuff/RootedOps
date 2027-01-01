import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ai_claude_usage", ROOT / "scripts" / "ai_claude_usage.py")
cu = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = cu
spec.loader.exec_module(cu)
FIXTURES = ROOT / "tests" / "fixtures"
SCREEN = FIXTURES / "claude_usage_screen.raw"
NOW = dt.datetime(2026, 12, 21, 13, 0, tzinfo=dt.timezone.utc)


class ParserTests(unittest.TestCase):
    def test_real_screen_capture_yields_both_windows_with_resolved_resets(self):
        parsed = cu.parse_usage_screen(SCREEN.read_bytes(), now=NOW)
        self.assertEqual(parsed["plan_label"], "team")
        five, week = parsed["windows"]["five_hour"], parsed["windows"]["weekly_all_models"]
        self.assertEqual((five["used_percent"], week["used_percent"]), (14.0, 85.0))
        self.assertEqual(five["resets_at"], "2026-12-21T18:00:00+00:00")
        self.assertEqual(week["resets_at"], "2026-12-21T20:00:00+00:00")
        self.assertEqual(week["progress_text"], "day 7 of 7")
        self.assertEqual(parsed["extra_usage"], "not_enabled")

    def test_last_redraw_wins_and_junk_is_ignored(self):
        text = ("Current session\n██ 10%used\nResets 6pm (UTC) · 1m of 5h\n"
                "Current session\n███ 30%used\nResets 6pm (UTC) · 2m of 5h\n")
        self.assertEqual(cu.parse_usage_screen(text, now=NOW)["windows"]["five_hour"]["used_percent"], 30.0)
        self.assertEqual(cu.parse_usage_screen("Estimated cost:$0\nnothing", now=NOW)["windows"], {})
        bad = cu.parse_usage_screen("Current session\n 140%used\nResets 6pm (UTC)", now=NOW)
        self.assertEqual(bad["windows"], {})  # out of range is dropped, never clamped

    def test_reset_resolution_rolls_forward_and_handles_zones(self):
        p = lambda t, now=NOW: cu.parse_usage_screen(f"Current session\n5%used\nResets {t}", now=now)["windows"]
        self.assertEqual(p("11am (UTC)")["five_hour"]["resets_at"], "2026-12-22T11:00:00+00:00")  # next day
        self.assertEqual(p("Jan 3, 6:30am (UTC)")["five_hour"]["resets_at"], "2027-01-03T06:30:00+00:00")
        self.assertEqual(p("9am (America/New_York)")["five_hour"]["resets_at"], "2026-12-21T14:00:00+00:00")
        unknown = p("9am (Not/AZone)")["five_hour"]
        self.assertIsNone(unknown["resets_at"])
        self.assertEqual(unknown["resets_at_text"], "9am (Not/AZone)")

    def test_other_weekly_windows_are_kept_under_their_own_names(self):
        text = ("Current week (Sonnet only)\n20%used\nResets Dec 22, 8pm (UTC)\n"
                "Current week (Opus only)\n60%used\nResets Dec 22, 8pm (UTC)\n")
        self.assertEqual(sorted(cu.parse_usage_screen(text, now=NOW)["windows"]), ["weekly_opus", "weekly_sonnet"])


class InventoryTests(unittest.TestCase):
    OBS = {"observed_at": "2026-12-21T13:00:00+00:00", "windows": {
        "five_hour": {"used_percent": 14.0, "resets_at": "2026-12-21T18:00:00+00:00"},
        "weekly_all_models": {"used_percent": 85.0, "resets_at": "2026-12-21T20:00:00+00:00"}}}
    INV = {"resources": [{"linux_account": "ai-rooted", "provider": "claude", "authenticated": True,
                          "status": "quota_unknown", "quota_state": "unknown", "quota_groups": [],
                          "quota_reason": "team_allowance_query_not_supported"}]}

    def test_merge_makes_allowance_known_and_marks_exhaustion(self):
        merged = cu.merge_into_inventory(self.INV, self.OBS, account="ai-rooted")
        row = merged["resources"][0]
        self.assertEqual((row["status"], row["quota_state"]), ("ok", "available"))
        self.assertNotIn("quota_reason", row)
        self.assertEqual(row["quota_groups"][0]["windows"][1]["remaining_fraction"], 0.15)
        self.assertEqual(self.INV["resources"][0]["status"], "quota_unknown")  # input untouched
        full = json.loads(json.dumps(self.OBS))
        full["windows"]["weekly_all_models"]["used_percent"] = 100.0
        self.assertEqual(cu.merge_into_inventory(self.INV, full, account="ai-rooted")["resources"][0]["quota_state"],
                         "exhausted")
        partial = {"observed_at": self.OBS["observed_at"], "windows": {"five_hour": self.OBS["windows"]["five_hour"]}}
        self.assertEqual(cu.merge_into_inventory(self.INV, partial, account="ai-rooted")["resources"][0]
                         ["quota_state"], "unknown")  # a missing window is never assumed available

    def test_unauthenticated_or_missing_rows_are_refused(self):
        with self.assertRaises(cu.UsageError):
            cu.merge_into_inventory(self.INV, self.OBS, account="ai-dank")
        inv = json.loads(json.dumps(self.INV))
        inv["resources"][0]["authenticated"] = False
        with self.assertRaises(cu.UsageError):
            cu.merge_into_inventory(inv, self.OBS, account="ai-rooted")


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.keylog = Path(self.tmp.name) / "keys.log"
        self.fake = Path(self.tmp.name) / "claude"
        self.fake.write_text(f"#!{sys.executable}\n" + (FIXTURES / "fake_claude_tui.py").read_text().split("\n", 1)[1])
        self.fake.chmod(0o755)
        self.env = {"PATH": os.environ["PATH"], "FAKE_CLAUDE_KEYLOG": str(self.keylog),
                    "FAKE_CLAUDE_SCREEN": str(SCREEN), "USER": "ai-rooted"}

    def run_collect(self, **env):
        return cu.collect(claude=str(self.fake), cwd=self.tmp.name, env={**self.env, **env}, timeout=30,
                          ready_timeout=8, usage_timeout=4.0)

    def test_collection_sends_only_prompt_free_keystrokes_and_returns_the_observation(self):
        obs = self.run_collect()
        self.assertEqual(obs["windows"]["weekly_all_models"]["used_percent"], 85.0)
        self.assertEqual(obs["inference_requests"], 0)
        self.assertEqual(obs["keystrokes_sent"], ["/usage", "\r", "\x1b", "/exit\r"])
        received = b"".join(self.keylog.read_bytes().split(b"|"))
        self.assertEqual(received, b"/usage\r\x1b/exit\r")  # what the program actually received

    def test_api_route_credentials_prevent_the_run_entirely(self):
        with self.assertRaises(cu.UsageError) as ctx:
            self.run_collect(ANTHROPIC_API_KEY="sk-ant-secretvalue")
        self.assertEqual(ctx.exception.code, "metered_credentials_present")
        self.assertNotIn("secretvalue", json.dumps(ctx.exception.facts))
        self.assertFalse(self.keylog.exists())  # the CLI was never started

    def test_logged_out_missing_binary_and_unparseable_screens_are_distinct_errors(self):
        with self.assertRaises(cu.UsageError) as ctx:
            self.run_collect(FAKE_CLAUDE_MODE="logged_out")
        self.assertEqual(ctx.exception.code, "unauthenticated")
        with self.assertRaises(cu.UsageError) as ctx:
            self.run_collect(FAKE_CLAUDE_MODE="no_windows")
        self.assertEqual(ctx.exception.code, "usage_screen_not_found")
        with self.assertRaises(cu.UsageError) as ctx:
            cu.collect(claude=str(Path(self.tmp.name) / "absent"), env=self.env)
        self.assertEqual(ctx.exception.code, "claude_not_found")


class ObservationPrivacyTests(unittest.TestCase):
    def test_observation_has_no_identity_or_credentials(self):
        parsed = cu.parse_usage_screen(SCREEN.read_bytes(), now=NOW)
        text = json.dumps(cu.observation(parsed, NOW))
        self.assertNotIn("@", text)
        self.assertNotIn("token", text.lower())


if __name__ == "__main__":
    unittest.main()
