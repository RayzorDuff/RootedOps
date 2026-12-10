"""Deterministic regressions for the operator access and testing guide generator."""

import importlib.util
import json
import shlex
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
ACCESS_PATH = ROOT / "tests/orgworks/operator_access.py"

spec = importlib.util.spec_from_file_location("operator_access", ACCESS_PATH)
operator_access = importlib.util.module_from_spec(spec)
spec.loader.exec_module(operator_access)


class OperatorAccessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.org = base / "org"
        self.mf = base / "mf"
        self.org.mkdir()
        self.mf.mkdir()
        self.secret_tokens = [
            "SYNTHETIC-APPSMITH-PASS-001",
            "SYNTHETIC-GLOBAL-PASS-002",
            "SYNTHETIC-RESTRICTED-PASS-003",
            "SYNTHETIC-MF-ADMIN-PASS-004",
            "SYNTHETIC-MF-MACHINE-PASS-005",
            "SYNTHETIC-MF-EXISTING-PASS-006",
            "SYNTHETIC-MF-NEW-PASS-007",
        ]
        (self.org / "operator-access.json").write_text(json.dumps({
            "appsmith": {
                "url": "https://appsmith.orgworks.test:18444/app/orgworks-native/page/edit",
                "username": "orgworks-operator@example.com",
                "password": self.secret_tokens[0],
            },
            "native": {
                "url": "https://panel.orgworks.test:18446/app/orgworks-native/page",
            },
            "authentik": {
                "global": ["orgworks-oidc-operator", self.secret_tokens[1]],
                "restricted": ["orgworks-restricted", self.secret_tokens[2]],
            },
        }))
        (self.mf / "mailflow-access.json").write_text(json.dumps({
            "url": "https://mailflow.orgworks.test:18445",
            "local_admin": {
                "username": "existing@dankmushrooms.net",
                "password": self.secret_tokens[3],
            },
            "users": {
                "machine": {"username": "mf-machine", "password": self.secret_tokens[4]},
                "existing": {"username": "mf-existing", "password": self.secret_tokens[5]},
                "new": {"username": "mf-new", "password": self.secret_tokens[6]},
            },
        }))
        self.now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        self.org_end = self.now + timedelta(hours=4)
        self.mf_end = self.now + timedelta(hours=3, minutes=50)

    def test_guide_uses_active_checkout_and_covers_all_six_accounts_without_leaking_secrets(self):
        checkout = "/home/rootedops/RootedOps-OrgWorks-dev"
        guide = operator_access.render_output(
            self.org,
            self.mf,
            self.org_end,
            self.mf_end,
            "access",
            checkout,
            now=self.now,
            pin_reader=lambda _p: "PINVALUE=",
            check_sockets=False,
        )
        self.assertIn(f"cd {checkout} && tests/orgworks/operator-evaluation.sh native start", guide)
        self.assertIn(f"cd {checkout} && tests/orgworks/operator-evaluation.sh native status", guide)
        self.assertIn(f"cd {checkout} && tests/orgworks/operator-evaluation.sh native stop", guide)
        self.assertNotIn("/home/rootedops/RootedOps-OrgWorks ", guide)
        self.assertNotIn("/home/rootedops/RootedOps-OrgWorks'", guide)

        for expected_phrase in (
            "Private Appsmith developer account [LOCAL Appsmith login]",
            "Global OrgWorks Authentik administrator [AUTHENTIK SSO login]",
            "Restricted Dank Mushrooms OrgWorks administrator [AUTHENTIK SSO login]",
            "MailFlow existing and new identities [AUTHENTIK SSO login",
            "MailFlow provisioned recipient identity [AUTHENTIK SSO login",
            "MailFlow local administrator [LOCAL MailFlow login",
            "Formatted OrgWorks credentials:",
            "Formatted MailFlow credentials:",
        ):
            self.assertIn(expected_phrase, guide)

        for secret in self.secret_tokens:
            self.assertNotIn(secret, guide)

        # Verify both generated credential retrieval remote commands execute cleanly locally.
        lines = guide.splitlines()
        for header, expected_out in (
            ("Formatted OrgWorks credentials:", "SYNTHETIC-APPSMITH-PASS-001"),
            ("Formatted MailFlow credentials:", "SYNTHETIC-MF-MACHINE-PASS-005"),
        ):
            cmd_line = lines[lines.index(header) + 1]
            tokens = shlex.split(cmd_line)
            self.assertEqual(tokens[0], "ssh")
            remote_cmd = tokens[2]
            proc = subprocess.run(["sh", "-c", remote_cmd], capture_output=True, text=True, check=True)
            self.assertIn(expected_out, proc.stdout)

    def test_launcher_checks_expiry_and_forwards_viewer_socket(self):
        script = operator_access.render_output(
            self.org,
            self.mf,
            self.org_end,
            self.mf_end,
            "launcher",
            "/home/rootedops/RootedOps-OrgWorks-dev",
            now=self.now,
            pin_reader=lambda _p: "PINVALUE=",
            check_sockets=False,
        )
        self.assertTrue(script.startswith("#!/bin/sh\n"))
        self.assertIn("127.0.0.1:18446:", script)
        self.assertIn("https://panel.orgworks.test:18446/app/orgworks-native/page", script)
        for secret in self.secret_tokens:
            self.assertNotIn(secret, script)

    def test_expired_evaluation_exits_with_message(self):
        with self.assertRaises(SystemExit) as ctx:
            operator_access.render_output(
                self.org,
                self.mf,
                self.now - timedelta(seconds=1),
                self.mf_end,
                "access",
                "/home/rootedops/RootedOps-OrgWorks-dev",
                now=self.now,
                pin_reader=lambda _p: "PINVALUE=",
                check_sockets=False,
            )
        self.assertIn("Evaluation expired", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
