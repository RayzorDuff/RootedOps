from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from check_omnigent_config import read_env, validate
import host_recovery


VERIFIED_SERVER_IMAGE = (
    "ghcr.io/omnigent-ai/omnigent-server:v0.24.0"
    "@sha256:c5d7fad37e08c5b65d4fce1433e13a982e55354f8742dff2c2368a9acee5b076"
)
VERIFIED_POSTGRES_IMAGE = (
    "postgres:16.14-alpine3.22"
    "@sha256:786dab398303b8ce7cb76b407bb21ef2e4dfbbbd4c6abcf3d29b3130467ffdbc"
)


def complete():
    return {
        "OMNIGENT_SERVER_IMAGE": VERIFIED_SERVER_IMAGE,
        "OMNIGENT_POSTGRES_IMAGE": VERIFIED_POSTGRES_IMAGE,
        "OMNIGENT_DB_PASSWORD": "c" * 64,
        "OMNIGENT_DOMAIN": "omnigent.example.org",
        "OMNIGENT_PUBLIC_HOST": "omnigent.example.org",
        "OMNIGENT_OIDC_ISSUER": "https://auth.example.org/application/o/omnigent/",
        "OMNIGENT_OIDC_ORIGIN_HOST": "auth.example.org",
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

    def test_cookie_secret_must_satisfy_the_pinned_server(self):
        # Omnigent v0.24.0 hex-decodes the cookie secret and refuses to start below 32 bytes. A 48-character
        # hex value and a 64-character non-hex value both passed the earlier length-only check.
        for bad in ("a" * 48, "g" * 64, "a" * 63, "a" * 31):
            values = complete()
            values["OMNIGENT_OIDC_COOKIE_SECRET"] = bad
            with self.assertRaisesRegex(ValueError, "COOKIE_SECRET must (be hexadecimal|contain at least 32)"):
                validate(values)
        values = complete()
        values["OMNIGENT_OIDC_COOKIE_SECRET"] = "0123456789abcdef" * 4
        validate(values)

    def test_rejects_unrestricted_or_insecure_identity(self):
        for key, value in (
            ("OMNIGENT_OIDC_ISSUER", "http://auth.example.org"),
            ("OMNIGENT_OIDC_ALLOWED_DOMAINS", ""),
            ("OMNIGENT_OIDC_ALLOWED_DOMAINS", "*"),
            ("OMNIGENT_OIDC_ALLOWED_DOMAINS", "example.org,*.evil.test"),
            ("OMNIGENT_AUTH_ENABLED", "0"),
            ("OMNIGENT_AUTH_PROVIDER", "accounts"),
            ("OMNIGENT_DOMAIN", "other.example.org"),
        ):
            values = complete()
            values[key] = value
            with self.assertRaises(ValueError):
                validate(values)

    def test_local_origin_matches_issuer_and_legacy_production_default(self):
        values = complete()
        values.pop("OMNIGENT_OIDC_ORIGIN_HOST")
        with self.assertRaisesRegex(ValueError, "must match"):
            validate(values)
        values["OMNIGENT_OIDC_ISSUER"] = "https://auth.danks.store/application/o/omnigent/"
        validate(values)
        for host in ("auth.other.example", "https://auth.danks.store", "auth.danks.store:443"):
            values["OMNIGENT_OIDC_ORIGIN_HOST"] = host
            with self.assertRaises(ValueError):
                validate(values)

    def test_accepts_complete_private_configuration(self):
        validate(complete())

    def test_device_authorization_requires_explicit_secure_configuration(self):
        validate(complete())
        validate(dict(
            complete(),
            OMNIGENT_DEVICE_GRANT_ENABLED="false",
            OMNIGENT_DEVICE_CLIENT_SECRET="",
        ))
        for secret in ("", "short"):
            with self.assertRaisesRegex(ValueError, "private client secret"):
                validate(dict(
                    complete(),
                    OMNIGENT_DEVICE_GRANT_ENABLED="true",
                    OMNIGENT_DEVICE_CLIENT_SECRET=secret,
                ))
        with self.assertRaisesRegex(ValueError, "must be true or false"):
            validate(dict(
                complete(),
                OMNIGENT_DEVICE_GRANT_ENABLED="invalid",
            ))
        validate(dict(
            complete(),
            OMNIGENT_DEVICE_GRANT_ENABLED="true",
            OMNIGENT_DEVICE_CLIENT_SECRET="f" * 64,
        ))

    def test_pinned_agent_settings_are_inert_or_reviewed(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("ai_omnigent_agents_it", ROOT / "scripts/ai_omnigent_agents.py")
        agents = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(agents)
        validate(dict(complete(), OMNIGENT_AGENT_SPEC_DIR=""))
        with tempfile.TemporaryDirectory() as td:
            staged, active = Path(td) / "staged", Path(td) / "active"
            spec_bytes = agents.spec_bytes({"name": "ro-claude-code", "executor": {"harness": "claude-native",
                                                                                     "model": "sonnet"}})
            plan_doc = {"register": [{"agent_name": "ro-claude-code", "ready_hosts": ["ai-rooted"]}],
                        "withheld": []}
            files = {"ro-claude-code.yaml": spec_bytes}
            agents.write_directory(staged, files, agents.manifest_for(files, plan_doc, {}))
            roster = {"kind": agents.ROSTER_KIND, "omnigent_version": agents.OMNIGENT_VERSION,
                      "names": ["claude-native-ui", "polly"]}
            # A staged render is never mounted: the server reads only an activated directory.
            with self.assertRaisesRegex(ValueError, "active"):
                validate(dict(complete(), OMNIGENT_AGENT_SPEC_DIR=str(staged)))
            agents.activate(staged, active, roster)
            validate(dict(complete(), OMNIGENT_AGENT_SPEC_DIR=str(active)))
            (active / "server.env").chmod(0o666)
            with self.assertRaisesRegex(ValueError, "writable"):
                validate(dict(complete(), OMNIGENT_AGENT_SPEC_DIR=str(active)))
        for bad in ({"OMNIGENT_BUILTIN_AGENT_DIRS": "/etc/omnigent/agents/ro-claude-code.yaml"},
                    {"OMNIGENT_BUILTIN_AGENT_DIRS": ""},
                    {"OMNIGENT_SEEDED_AGENTS": "polly"},
                    {"OMNIGENT_AGENT_SPEC_DIR": "relative/dir"},
                    {"OMNIGENT_AGENT_SPEC_DIR": "/nonexistent/rootedops-agents"}):
            with self.assertRaises(ValueError, msg=bad):
                validate(dict(complete(), **bad))

    def test_env_example_pins_verified_digests_and_leaves_secrets_blank(self):
        env_values = host_recovery.template()
        self.assertEqual(env_values["OMNIGENT_SERVER_IMAGE"], VERIFIED_SERVER_IMAGE)
        self.assertEqual(env_values["OMNIGENT_POSTGRES_IMAGE"], VERIFIED_POSTGRES_IMAGE)
        self.assertEqual(env_values["OMNIGENT_PUBLIC_HOST"], "omnigent.dankmushrooms.net")
        self.assertEqual(env_values["OMNIGENT_OIDC_ISSUER"], "https://auth.danks.store/application/o/omnigent/")
        self.assertEqual(env_values["OMNIGENT_OIDC_ALLOWED_DOMAINS"], "")
        self.assertEqual(env_values["OMNIGENT_OIDC_ORIGIN_HOST"], "auth.danks.store")
        self.assertEqual(env_values["OMNIGENT_DEVICE_GRANT_ENABLED"], "false")
        self.assertEqual(env_values["OMNIGENT_DEVICE_CLIENT_SECRET"], "")
        for secret in (
            "OMNIGENT_DB_PASSWORD",
            "OMNIGENT_OIDC_CLIENT_ID",
            "OMNIGENT_OIDC_CLIENT_SECRET",
            "OMNIGENT_OIDC_COOKIE_SECRET",
        ):
            self.assertEqual(env_values[secret], "")

    def test_env_must_be_private_regular_file_and_handles_quotes(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / ".env"
            p.write_text("A='single'\nB=\"double\"\nC=bare\n")
            p.chmod(0o600)
            self.assertEqual({"A": "single", "B": "double", "C": "bare"}, read_env(p))
            p.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "mode 0600"):
                read_env(p)
            link = Path(td) / ".env-link"
            link.symlink_to(p)
            with self.assertRaisesRegex(ValueError, "symlink"):
                read_env(link)

    def test_compose_registers_hardened_opt_in_services_only(self):
        compose = yaml.safe_load((ROOT / "docker/docker-compose.yml").read_text())
        server = compose["services"]["omnigent"]
        postgres = compose["services"]["omnigent-postgres"]
        self.assertIn("omnigent", server["profiles"])
        self.assertIn("omnigent", postgres["profiles"])
        self.assertNotIn("ports", postgres)
        self.assertEqual(["127.0.0.1:${OMNIGENT_HTTP_PORT:-18080}:8000"], server["ports"])
        self.assertEqual(["omnigent_data:/data",
                          "${OMNIGENT_AGENT_SPEC_DIR:-./omnigent-agents-none}:/etc/omnigent/agents:ro"],
                         server["volumes"])
        # Seeding variables come only from the active directory's server.env, and stay unset without one.
        self.assertEqual([{"path": "${OMNIGENT_AGENT_SPEC_DIR:-./omnigent-agents-none}/server.env",
                           "required": False}], server["env_file"])
        self.assertNotIn("OMNIGENT_BUILTIN_AGENT_DIRS", server["environment"])
        self.assertNotIn("OMNIGENT_SEEDED_AGENTS", server["environment"])
        self.assertEqual([p.name for p in (ROOT / "docker/omnigent-agents-none").iterdir()], ["README.md"])
        self.assertEqual(server["extra_hosts"], ["${OMNIGENT_OIDC_ORIGIN_HOST:-auth.danks.store}:host-gateway"])
        self.assertNotIn("extra_hosts", postgres)
        self.assertTrue(server["read_only"])
        self.assertTrue(server["init"])
        self.assertEqual(["ALL"], server["cap_drop"])
        self.assertIn("no-new-privileges:true", server["security_opt"])
        self.assertIn("no-new-privileges:true", postgres["security_opt"])
        self.assertEqual("1", server["environment"]["OMNIGENT_AUTH_ENABLED"])
        self.assertEqual("oidc", server["environment"]["OMNIGENT_AUTH_PROVIDER"])
        self.assertEqual(
            "${OMNIGENT_DEVICE_GRANT_ENABLED:-false}",
            server["environment"]["OMNIGENT_DEVICE_GRANT_ENABLED"],
        )
        self.assertEqual(
            "${OMNIGENT_DEVICE_CLIENT_SECRET:-}",
            server["environment"]["OMNIGENT_DEVICE_CLIENT_SECRET"],
        )
        self.assertEqual("/data/admin-credentials", server["environment"]["OMNIGENT_ADMIN_CREDENTIALS_PATH"])
        self.assertIn("healthcheck", server)
        self.assertIn("healthcheck", postgres)
        rendered_block = yaml.safe_dump({"omnigent": server, "omnigent-postgres": postgres})
        self.assertNotIn("docker.sock", rendered_block)
        self.assertNotIn("/home/", rendered_block)

    def test_nginx_vhosts_proxy_loopback_with_websocket_headers(self):
        for rel, expected_host in (
            ("nginx/omnigent.conf", "omnigent-test.dankmushrooms.net"),
            ("nginx/production/omnigent.conf", "omnigent.dankmushrooms.net"),
        ):
            content = (ROOT / rel).read_text()
            self.assertIn(f"server_name {expected_host};", content)
            self.assertIn("proxy_pass http://127.0.0.1:18080;", content)
            self.assertIn("proxy_set_header Upgrade $http_upgrade;", content)
            self.assertIn('proxy_set_header Connection "upgrade";', content)
            self.assertIn("proxy_buffering off;", content)

    def test_host_installer_syntax_and_safety_guards(self):
        script = ROOT / "scripts/install_omnigent_host.sh"
        subprocess.run(["bash", "-n", str(script)], check=True)
        text = script.read_text()
        self.assertIn('OMNIGENT_VERSION="0.24.0"', text)
        self.assertIn('OMNIGENT_SKIP_WEB_UI=true uv pip install', text)
        self.assertIn("EUID", text)
        self.assertIn("https://*", text)
        self.assertIn("Refusing symlinked", text)
        self.assertIn('"$install_dir/bin/omnigent" login "$server"', text)
        self.assertIn('"$install_dir/bin/omni" host enable --server "$server"', text)
        self.assertIn('"$install_dir/bin/omni" host status', text)
        # Verify runtime refusal of non-HTTPS URL without touching $HOME.
        bad_url = subprocess.run(
            ["bash", str(script), "http://insecure.example.test"],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(bad_url.returncode, 0)
        self.assertIn("HTTPS", bad_url.stderr)

    def test_native_host_name_configuration_preserves_identity(self):
        import os
        script = (ROOT / "scripts/install_omnigent_host.sh").read_text()
        self.assertIn('host_name="${2:-$(id -un)}"', script)
        code = script.split('<<\'PY\'\n', 1)[1].split('\nPY\n', 1)[0]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            module = root / "omnigent/host"
            module.mkdir(parents=True)
            (module / "identity.py").write_text(
                "import os\nfrom pathlib import Path\ndef host_config_path():\n    return Path(os.environ['TEST_CONFIG'])\n"
            )
            config = root / "config.yaml"
            config.write_text("host:\n  host_id: existing-id\n  name: localhost\nother: preserved\n")
            env = dict(os.environ, PYTHONPATH=td, TEST_CONFIG=str(config))
            for key in ("OMNIGENT_HOST_ID", "OMNIGENT_HOST_NAME"):
                env.pop(key, None)
            for name in ("ai-dank", "ai-dank", "ai-edanks"):
                subprocess.run([sys.executable, "-c", code, name], env=env, check=True)
                self.assertEqual(yaml.safe_load(config.read_text()), {
                    "host": {"host_id": "existing-id", "name": name},
                    "other": "preserved",
                })
                self.assertEqual(config.stat().st_mode & 0o777, 0o600)
            before = config.read_bytes()
            self.assertNotEqual(subprocess.run(
                [sys.executable, "-c", code, "bad/name"], env=env,
                capture_output=True).returncode, 0)
            self.assertEqual(config.read_bytes(), before)
            config.unlink()
            subprocess.run([sys.executable, "-c", code, "ai-rooted"], env=env, check=True)
            self.assertEqual(yaml.safe_load(config.read_text()), {"host": {"name": "ai-rooted"}})

    def test_host_recovery_keeps_omnigent_disabled_and_sanitized_in_testn(self):
        env = host_recovery.environment()
        self.assertEqual(env["COMPOSE_PROFILES"], "")
        # TestN never inherits pinned production agents.
        self.assertEqual(env.get("OMNIGENT_BUILTIN_AGENT_DIRS", ""), "")
        self.assertEqual(env.get("OMNIGENT_AGENT_SPEC_DIR", ""), "")
        self.assertEqual(env["OMNIGENT_DOMAIN"], "omnigent-test.dankmushrooms.net")
        self.assertEqual(env["OMNIGENT_PUBLIC_HOST"], "omnigent-test.dankmushrooms.net")
        self.assertEqual(env["OMNIGENT_OIDC_ORIGIN_HOST"], host_recovery.HOSTS["authentik"])
        self.assertEqual(env["OMNIGENT_OIDC_ISSUER"], "https://" + host_recovery.HOSTS["authentik"] + "/application/o/omnigent/")
        self.assertEqual(env["OMNIGENT_OIDC_CLIENT_ID"], "")
        self.assertEqual(env["OMNIGENT_OIDC_CLIENT_SECRET"], "")
        self.assertEqual(env["OMNIGENT_DEVICE_GRANT_ENABLED"], "false")
        self.assertEqual(env["OMNIGENT_DEVICE_CLIENT_SECRET"], "")
        self.assertEqual(len(env["OMNIGENT_DB_PASSWORD"]), 64)
        self.assertEqual(len(env["OMNIGENT_OIDC_COOKIE_SECRET"]), 64)

    def test_capability_registry_is_valid_yaml_without_secrets(self):
        registry = yaml.safe_load((ROOT / "docs/ai/resource-capability-registry.yaml").read_text())
        self.assertEqual(registry["schema_version"], 1)
        ids = {item["id"] for item in registry["resources"]}
        self.assertIn("omnigent-control-plane", ids)
        self.assertIn("ai-dank-antigravity-acp", ids)
        self.assertIn("mac-antigravity", ids)
        self.assertIn("dell-ollama", ids)


if __name__ == "__main__":
    unittest.main()
