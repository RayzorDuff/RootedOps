import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
STACK = ROOT / "deploy" / "omnigent-eval"
sys.path.insert(0, str(ROOT / "scripts"))
from check_omnigent_eval_config import validate


def env_values(text):
    result = {}
    for line in text.splitlines():
        if "=" not in line or line.startswith("#"):
            continue
        key, value = line.split("=", 1)
        result[key] = value.strip().strip("'").strip('"')
    return result


class OmnigentDeploymentTests(unittest.TestCase):
    def test_compose_is_pinned_and_has_no_host_docker_or_filesystem_access(self):
        compose = (STACK / "compose.yaml").read_text()
        self.assertIn("ghcr.io/omnigent-ai/omnigent-server:v0.24.0", compose)
        self.assertIn("postgres:16.14-alpine3.22", compose)
        self.assertIn('"127.0.0.1:${OMNIGENT_EVAL_PORT:-18080}:8000"', compose)
        self.assertIn("cap_drop:", compose)
        self.assertIn("no-new-privileges:true", compose)
        self.assertIn("read_only: true", compose)
        self.assertIn("artifact-data:/data", compose)
        self.assertNotIn("/var/run/docker.sock", compose)
        self.assertNotIn("/home/", compose)
        self.assertNotIn("privileged: true", compose)

    def _copy_bootstrap(self, root):
        stack = root / "deploy" / "omnigent-eval"
        stack.mkdir(parents=True)
        shutil.copy(STACK / "bootstrap.sh", stack / "bootstrap.sh")
        shutil.copy(STACK / ".env.example", stack / ".env.example")
        return stack

    def test_bootstrap_generates_private_secrets_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            stack = self._copy_bootstrap(Path(tmp))
            run = subprocess.run(
                ["bash", str(stack / "bootstrap.sh")],
                text=True, capture_output=True, check=True,
            )
            env_path = stack / ".env"
            self.assertEqual(env_path.stat().st_mode & 0o777, 0o600)
            first = env_path.read_text()
            values = env_values(first)
            for key in ("POSTGRES_PASSWORD", "OMNIGENT_OIDC_COOKIE_SECRET", "OMNIGENT_ACCOUNTS_COOKIE_SECRET"):
                self.assertEqual(len(values[key]), 64)
                self.assertNotIn(values[key], run.stdout)
            subprocess.run(["bash", str(stack / "bootstrap.sh")], check=True, capture_output=True)
            self.assertEqual(env_path.read_text(), first)

    def test_bootstrap_refuses_symlink_and_non_private_existing_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            stack = self._copy_bootstrap(Path(tmp))
            target = stack / ".env"
            target.symlink_to(stack / ".env.example")
            failed = subprocess.run(["bash", str(stack / "bootstrap.sh")], text=True, capture_output=True)
            self.assertNotEqual(failed.returncode, 0)
            target.unlink()
            shutil.copy(stack / ".env.example", target)
            target.chmod(0o644)
            failed = subprocess.run(["bash", str(stack / "bootstrap.sh")], text=True, capture_output=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("mode 0600", failed.stderr)

    def test_config_validator_requires_private_oidc_and_does_not_echo_secrets(self):
        env = (STACK / ".env.example").read_text()
        self.assertIn("OMNIGENT_AUTH_PROVIDER=oidc", env)
        validator = (ROOT / "scripts" / "check_omnigent_eval_config.py").read_text()
        for required in ("OMNIGENT_OIDC_ISSUER", "OMNIGENT_OIDC_CLIENT_ID",
                         "OMNIGENT_OIDC_CLIENT_SECRET", "OMNIGENT_OIDC_ALLOWED_DOMAINS"):
            self.assertIn(required, validator)
        self.assertIn("mode 0600", validator)
        self.assertNotIn("print(values", validator)

    def test_validator_accepts_oidc_and_rejects_empty_or_non_oidc_config(self):
        valid = {
            "POSTGRES_PASSWORD": "a" * 64,
            "OMNIGENT_OIDC_COOKIE_SECRET": "b" * 64,
            "OMNIGENT_AUTH_ENABLED": "1",
            "OMNIGENT_AUTH_PROVIDER": "oidc",
            "OMNIGENT_DOMAIN": "evaluation.example.test",
            "OMNIGENT_OIDC_ISSUER": "https://auth.example.test/application/o/omnigent/",
            "OMNIGENT_OIDC_CLIENT_ID": "evaluation-client",
            "OMNIGENT_OIDC_CLIENT_SECRET": "c" * 32,
            "OMNIGENT_OIDC_ALLOWED_DOMAINS": "example.test",
        }
        validate(valid)
        invalid = dict(valid, OMNIGENT_AUTH_PROVIDER="accounts")
        with self.assertRaisesRegex(ValueError, "requires Omnigent OIDC"):
            validate(invalid)
        invalid = dict(valid, OMNIGENT_OIDC_ISSUER="http://auth.example.test/")
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            validate(invalid)

    def test_shell_scripts_parse_without_running_deployments(self):
        for relative in (
            "deploy/omnigent-eval/bootstrap.sh",
            "scripts/backup_omnigent_eval.sh",
            "scripts/restore_omnigent_eval.sh",
            "scripts/install_omnigent_eval_host.sh",
        ):
            subprocess.run(["bash", "-n", str(ROOT / relative)], check=True)

    def test_recovery_scripts_keep_restore_non_executing(self):
        backup = (ROOT / "scripts" / "backup_omnigent_eval.sh").read_text()
        restore = (ROOT / "scripts" / "restore_omnigent_eval.sh").read_text()
        self.assertIn("pg_dump", backup)
        self.assertIn("/data/artifacts", backup)
        self.assertIn("sha256sum", backup)
        self.assertIn('up -d postgres', restore)
        self.assertIn('stop postgres', restore)
        self.assertIn("OMNIGENT_AUTH_PROVIDER", restore)
        self.assertIn("OMNIGENT_ACCOUNTS_COOKIE_SECRET", restore)
        self.assertIn("OMNIGENT_ACCOUNTS_BASE_URL", restore)
        self.assertNotIn('up -d omnigent', restore)
        self.assertNotIn("docker.sock", restore)


if __name__ == "__main__":
    unittest.main()
