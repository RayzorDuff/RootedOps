"""#286 Dell readiness states. Synthetic observations; nothing is contacted."""

import contextlib
import datetime as dt
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("dell_probe_under_test", ROOT / "scripts/ai_dell_availability_probe.py")
dell = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dell)

NOW = dt.datetime(2027, 1, 4, 23, 30, tzinfo=dt.timezone.utc)  # a Monday
MODEL = "gpt-oss-mac-ai:32k"
SHIPPED = ROOT / "config/agentworks/dell.json"


def config(**changes):
    return dict(dell.load_config(SHIPPED), enabled=True, **changes)


def observation(**changes):
    return dict({"healthy": True, "models": [MODEL], "digests": {MODEL: "abc123"}, "resident": []}, **changes)


def resident(name=MODEL, context=32768, minutes=5):
    return {"name": name, "context_length": context, "expires_at": (NOW + dt.timedelta(minutes=minutes)).isoformat()}


class ReadinessTests(unittest.TestCase):
    def state(self, found, cfg=None):
        return dell.readiness(found, cfg or config(), {"text": "pending", "shell": "failed"}, now=NOW)

    def test_the_shipped_configuration_is_inert(self):
        self.assertFalse(dell.load_config(SHIPPED)["enabled"])
        with patch.object(dell, "probe") as contacted, contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(dell.main(["--config", str(SHIPPED)]), 1)
        contacted.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())["state"], "disabled")

    def test_each_state(self):
        cases = [("offline", {"healthy": False, "error": "unreachable"}), ("unknown", None),
                 ("degraded", observation(models=["other"])),
                 ("degraded", observation(resident=[resident(context=16384)])),
                 ("busy", observation(resident=[resident(minutes=-5)])),
                 ("busy", observation(resident=[resident("qwen")])),
                 ("available", observation(resident=[resident()]))]
        for expected, found in cases:
            self.assertEqual(self.state(found)["state"], expected, found)
        self.assertEqual(self.state(observation(), config(model_digest="fff"))["state"], "degraded")

    def test_reachable_is_not_qualified_and_there_is_no_hosted_fallback(self):
        found = self.state(observation())
        self.assertEqual((found["state"], found["qualified_for"], found["hosted_fallback"]), ("available", [], False))
        self.assertIn("reachable, but qualified for no capability", found["reasons"])
        self.assertEqual(dell.qualifications()["workspace-write"], "failed")

    def test_overnight_window_crosses_midnight_in_the_configured_zone(self):
        night = [{"days": [0], "start": "22:00", "end": "07:00"}]
        cfg = config(available_windows=night)
        self.assertEqual(self.state(observation(), cfg)["state"], "available")
        tuesday = dell.readiness(observation(), cfg, {}, now=NOW + dt.timedelta(hours=7))
        self.assertEqual(tuesday["state"], "available")
        midday = dell.readiness(observation(), cfg, {}, now=NOW - dt.timedelta(hours=11))
        self.assertEqual(midday["state"], "outside_window")
        self.assertEqual(self.state(observation(), config(available_windows=night, timezone="Asia/Tokyo"))["state"],
                         "outside_window")
        self.assertEqual(self.state(observation(), config(available_windows=[]))["state"], "outside_window")


if __name__ == "__main__":
    unittest.main()
