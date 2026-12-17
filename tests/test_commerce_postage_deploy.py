import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import sys
import types

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from commerce_postage_role import resolve_postage_role


class PostageRoleTests(unittest.TestCase):
    def test_role_from_private_projected_dsn(self):
        with tempfile.TemporaryDirectory() as tmp:
            dotenv = Path(tmp) / ".env"
            dotenv.write_text("MP_POSTAGE_DSN=synthetic\nERP_AUTHORIZATION=synthetic\nCOMMERCE_POSTAGE_EVIDENCE_KEY=synthetic\n")
            dotenv.chmod(0o600)
            pkg = types.ModuleType("psycopg")
            module = types.ModuleType("psycopg.conninfo")
            pkg.conninfo = module
            with patch.dict(sys.modules, {"psycopg": pkg, "psycopg.conninfo": module}):
                for settings, expected in [
                    ({"user": "mp_postage", "dbname": "mp"}, "mp_postage"),
                    ({"user": "mp_postage", "dbname": "other"}, None),
                    ({"user": "postgres", "dbname": "mp"}, None),
                    ({"user": "name;DROP", "dbname": "mp"}, None),
                    ({"dbname": "mp"}, None),
                ]:
                    module.conninfo_to_dict = lambda _: settings
                    if expected:
                        self.assertEqual(resolve_postage_role(dotenv, "mp"), expected)
                    else:
                        with self.assertRaises(ValueError):
                            resolve_postage_role(dotenv, "mp")

    def test_deploy_passes_postage_role_as_psql_variable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shim = root / "python"
            shim.write_text("#!/bin/sh\nprintf 'mp_postage\\n'\n")
            shim.chmod(0o700)
            docker = root / "docker"
            log = root / "docker.log"
            docker.write_text(
                "#!/bin/sh\n"
                "if [ \"$1\" = inspect ]; then echo true; exit 0; fi\n"
                "printf '%s\\n' \"$@\" > \"$TEST_LOG\"\ncat >/dev/null\n"
            )
            docker.chmod(0o700)
            dotenv = root / ".env"
            dotenv.touch()
            env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"],
                       TEST_LOG=str(log), COMMERCE_DOCKER_DIRECT="1", COMMERCE_NO_SUDO="1")
            result = subprocess.run(
                ["bash", str(ROOT / "scripts/deploy_commerce.sh"), "--dotenv", str(dotenv),
                 "--python", str(shim), "--skip-inbox-schema", "--skip-systemd",
                 "--apply-postage-grants"], env=env, capture_output=True, text=True
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            args = log.read_text().splitlines()
            self.assertTrue(any('accounting_role=$2' in arg for arg in args))
            self.assertEqual(args[-1], "mp_postage")
            self.assertIn("POSTAGE_GRANTS_OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
