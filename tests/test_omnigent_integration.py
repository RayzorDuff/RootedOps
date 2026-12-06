import os
from pathlib import Path
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from check_omnigent_config import validate, read_env


def complete():
    return {
        "OMNIGENT_SERVER_IMAGE": "ghcr.io/omnigent-ai/omnigent-server:v0.24.0@sha256:" + "a" * 64,
        "OMNIGENT_POSTGRES_IMAGE": "postgres:16.14-alpine3.22@sha256:" + "b" * 64,
        "OMNIGENT_DB_PASSWORD": "c" * 64,
        "OMNIGENT_DOMAIN": "omnigent.example.org",
        "OMNIGENT_PUBLIC_HOST": "omnigent.example.org",
        "OMNIGENT_OIDC_ISSUER": "https://auth.example.org/application/o/omnigent/",
        "OMNIGENT_OIDC_CLIENT_ID": "client",
        "OMNIGENT_OIDC_CLIENT_SECRET": "d" * 64,
        "OMNIGENT_OIDC_COOKIE_SECRET": "e" * 64,
        "OMNIGENT_OIDC_ALLOWED_DOMAINS": "example.org",
    }


class OmnigentConfigTests(unittest.TestCase):
    def test_requires_immutable_images(self):
        for key in ("OMNIGENT_SERVER_IMAGE", "OMNIGENT_POSTGRES_IMAGE"):
            values = complete()
            values[key] = values[key].split("@", 1)[0]
            with self.assertRaisesRegex(ValueError, "immutable @sha256"):
                validate(values)

    def test_rejects_unrestricted_or_insecure_identity(self):
        for key, value in (("OMNIGENT_OIDC_ISSUER", "http://auth.example.org"),
                           ("OMNIGENT_OIDC_ALLOWED_DOMAINS", "")):
            values = complete()
            values[key] = value
            with self.assertRaises(ValueError):
                validate(values)

    def test_accepts_complete_private_configuration(self):
        validate(complete())

    def test_env_must_be_private_regular_file(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / ".env"
            p.write_text("A=b\n")
            p.chmod(0o600)
            self.assertEqual({"A": "b"}, read_env(p))
            p.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "mode 0600"):
                read_env(p)

    def test_compose_registers_opt_in_services_only(self):
        compose = yaml.safe_load((ROOT / "docker/docker-compose.yml").read_text())
        self.assertIn("omnigent", compose["services"]["omnigent"]["profiles"])
        self.assertIn("omnigent", compose["services"]["omnigent-postgres"]["profiles"])
        self.assertNotIn("ports", compose["services"]["omnigent-postgres"])
        self.assertEqual(["omnigent_data:/data"], compose["services"]["omnigent"]["volumes"])


if __name__ == "__main__":
    unittest.main()
