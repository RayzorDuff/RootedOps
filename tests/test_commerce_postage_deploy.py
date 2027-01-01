import os
import shutil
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
                    ({"user": "mp_shipping_accounting", "dbname": "mp"}, "mp_shipping_accounting"),
                    ({"user": "mp_shipping_accounting", "dbname": "other"}, None),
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

    def test_projection_preserves_libpq_escaping_without_evaluation(self):
        from commerce_order_worker_env import project, dotenv_dsn, InvalidDSN
        raw = r"""dbname=mp user=mp_shipping_accounting password='a b\'c"d\\e$#;=$(false)'"""
        quoted = '"' + raw.replace('\\', '\\\\').replace('"', '\\"').replace('$', '\\$') + '"'
        simple = "postgresql://mp_shipping_accounting:space%20%27%22%5C%24@localhost/mp"
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp) / '.env', Path(tmp) / 'postage.env'
            for value, expected in [(raw, raw), (quoted, raw), (simple, simple), ("'" + simple + "'", simple)]:
                with self.subTest(value=value):
                    source.write_text(f'MP_POSTAGE_DSN={value}\nERP_AUTHORIZATION=synthetic\n'
                                      'COMMERCE_POSTAGE_EVIDENCE_KEY=synthetic\n')
                    source.chmod(0o600)
                    original = source.read_bytes()
                    project(source, target, 'postage')
                    projected = dict(line.split('=', 1) for line in target.read_text().splitlines())
                    self.assertEqual(dotenv_dsn(projected['MP_POSTAGE_DSN']), expected)
                    self.assertEqual(source.read_bytes(), original)
                    if value != raw:
                        shell = subprocess.check_output(
                            ['bash', '-c', 'set -a; source "$1"; printf %s "$MP_POSTAGE_DSN"', '_', source])
                        self.assertEqual(shell.decode(), expected)
            for bad in ('"unterminated', "'unterminated", '"x"suffix', '""'):
                with self.assertRaises(InvalidDSN):
                    dotenv_dsn(bad)

    def test_libpq_round_trip_and_safe_failures(self):
        try:
            from psycopg.conninfo import make_conninfo, conninfo_to_dict
        except ImportError:
            self.skipTest('psycopg required')
        from commerce_order_worker_env import dotenv_dsn, project
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp) / '.env', Path(tmp) / 'postage.env'
            password = "sentinel secret ' \" \\ #$;&="
            dsn = make_conninfo(user='mp_shipping_accounting', dbname='mp', password=password)
            def write(value):
                source.write_text(f'MP_POSTAGE_DSN={value}\nERP_AUTHORIZATION=synthetic\n'
                                  'COMMERCE_POSTAGE_EVIDENCE_KEY=synthetic\n')
                source.chmod(0o600)
            for value in [dsn, '"' + dsn.replace('\\', '\\\\').replace('"', '\\"').replace('$', '\\$') + '"']:
                write(value)
                self.assertEqual(resolve_postage_role(source, 'mp'), 'mp_shipping_accounting')
                project(source, target, 'postage')
                values = dict(line.split('=', 1) for line in target.read_text().splitlines())
                self.assertEqual(conninfo_to_dict(dotenv_dsn(values['MP_POSTAGE_DSN']))['password'], password)
            for value, message in [('', 'Missing'), ('sentinel', 'Malformed'),
                                   (dsn.replace('dbname=mp', 'dbname=other'), 'database identity'),
                                   (dsn.replace('mp_shipping_accounting', 'other'), 'role mismatch'),
                                   (dsn + '\nMP_POSTAGE_DSN=sentinel', 'projection failed')]:
                write(value)
                result = subprocess.run([sys.executable, ROOT / 'scripts/commerce_postage_role.py',
                                         '--dotenv', source, '--database', 'mp'], capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertNotIn('sentinel', result.stderr + result.stdout)

    @unittest.skipUnless(shutil.which("flock"), "Linux host lock")
    def test_backup_and_deployment_contend_for_same_lock(self):
        import fcntl
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "backup").mkdir()
            for name in ("backup-stack.sh", "volume-tools.sh"):
                shutil.copy(ROOT / "backup" / name, root / "backup")
            dotenv = root / ".env"
            configured = root / "configured staging"
            dotenv.write_text(f'LOCAL_STAGING_PARENT="{configured}"\n')
            dotenv.chmod(0o600)
            env = dict(os.environ, COMMERCE_NO_SUDO="1")
            env.pop("LOCAL_STAGING_PARENT", None)
            deploy = ["bash", ROOT / "scripts/deploy_commerce.sh", "--dotenv", dotenv,
                      "--python", sys.executable, "--skip-systemd", "--skip-inbox-schema"]
            for parent in (configured, root / "override"):
                if parent != configured:
                    env["LOCAL_STAGING_PARENT"] = str(parent)
                parent.mkdir()
                with (parent / ".rootedops-backup.lock").open("w") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    for cmd in (["bash", root / "backup/backup-stack.sh"], deploy, deploy + ["--dry-run"]):
                        result = subprocess.run(cmd, env=env, capture_output=True, text=True)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn("backup", result.stderr.lower())
                        self.assertRegex(result.stderr, "running|in progress")
                subprocess.run(deploy, env=env, check=True, capture_output=True)

    def test_a_repeated_upgrade_starts_the_timers_a_failed_one_stopped(self):
        script = (ROOT / "scripts/deploy_commerce.sh").read_text()
        section = script[script.index("\nmutating=0\n"):script.index('\nif [[ -n "$BACKUP_DIR" ]]; then\n  echo "==> [2/6]')]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shim = root / "systemctl"
            shim.write_text('''#!/bin/bash
running="$STATE/running"
case "$1" in
  start) echo "$2" >>"$running" ;;
  stop) grep -Fxv "$2" "$running" >"$running.new"; mv "$running.new" "$running" ;;
  is-active) grep -Fxq "$3" "$running" ;;
  show) [[ "$*" == *Result* ]] && echo success || echo inactive ;;
esac
''')
            shim.chmod(0o700)
            running, kept = root / "running", root / "commerce-deploy-paused-timers"
            timer = "rootedops-commerce-notifications.timer"
            running.write_text(timer + "\n")

            def deploy(outcome):
                return subprocess.run(["bash", "-c", '''set -euo pipefail
SUDO=(env) RUN_DIR="$STATE" SKIP_SYSTEMD=0 SYSTEMD_DIR=/etc/systemd/system DRAIN_SECONDS=1 active=$(cat "$STATE/running")
''' + section + "\nmutating=1\n" + outcome], capture_output=True, text=True,
                                      env=dict(os.environ, STATE=tmp, PATH=f"{tmp}:{os.environ['PATH']}"))
            failed = deploy("exit 1")
            self.assertEqual((1, "", timer), (failed.returncode, running.read_text(), kept.read_text().strip()), failed.stderr)
            self.assertIn("run the upgrade again", failed.stderr)
            repeated = deploy("resume_timers\nmutating=0\npaused=()")
            self.assertEqual((0, timer), (repeated.returncode, running.read_text().strip()), repeated.stderr)
            self.assertFalse(kept.exists())
            held = deploy(': >"$PAUSED_FILE"; resume_timers; mutating=0; paused=()')  # hold --component notifications meanwhile
            self.assertEqual((0, ""), (held.returncode, running.read_text()), held.stderr)
        complete = script.index("Deployment changed service or authorization state")
        self.assertLess(complete, script.index('rm -f "$PAUSED_FILE"\n  keep_paused'))  # forgotten only after the last check

    def test_deploy_passes_postage_role_as_psql_variable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shim = root / "python"
            shim.write_text("#!/bin/sh\nprintf 'mp_shipping_accounting\\n'\n")
            shim.chmod(0o700)
            if not shutil.which("flock"):
                # This argument-forwarding test also runs on non-Linux workstations.
                lock = root / "flock"
                lock.write_text("#!/bin/sh\nexit 0\n")
                lock.chmod(0o700)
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
                       LOCAL_STAGING_PARENT=tmp, TEST_LOG=str(log), COMMERCE_DOCKER_DIRECT="1", COMMERCE_NO_SUDO="1")
            result = subprocess.run(
                ["bash", str(ROOT / "scripts/deploy_commerce.sh"), "--dotenv", str(dotenv),
                 "--python", str(shim), "--skip-inbox-schema", "--skip-systemd",
                 "--apply-postage-grants"], env=env, capture_output=True, text=True
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            args = log.read_text().splitlines()
            self.assertTrue(any('accounting_role=$2' in arg for arg in args))
            self.assertEqual(args[-1], "mp_shipping_accounting")
            self.assertIn("POSTAGE_GRANTS_OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
