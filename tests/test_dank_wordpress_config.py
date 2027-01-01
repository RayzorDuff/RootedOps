"""Settings hidden by a preserved Compose override. Compose itself renders the files; only "inspect" is faked."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import dank_wordpress_config as config  # noqa: E402

SPEC = importlib.util.spec_from_file_location('dank_production_overrides', ROOT / 'scripts/dank-wordpress-production.py')
production = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(production)

KEY = 'f' * 64
CASH = ['ROOTEDOPS_CASH_COMPLETION_KEY', 'ROOTEDOPS_CASH_COMPLETION_POLICY']


def canonical_extra():
    services = yaml.safe_load(config.CANONICAL.read_text())['services']
    return services[config.SERVICE]['environment'][config.EXTRA].replace('$$', '$')


class Parsing(unittest.TestCase):
    def test_statements(self):
        php = """define('A', "x;}"); // define('GONE', 1);
            /* define('GONE', 2); */ if (a('{')) { define("B", 1); define('C', 2); } else { d(); }
            # comment
            define('D', 'it\\'s');"""
        self.assertEqual([config.constants(s) for s in config.statements(php)], [['A'], ['B', 'C'], ['D']])
        self.assertEqual(len(config.statements(canonical_extra())), 10)

    def test_unreadable_configuration_is_refused(self):
        for php in ("define('A', 1)", "define('A", "if (x) {", "}", "/* open"):
            with self.subTest(php), self.assertRaises(config.ConfigError):
                config.statements(php)

    def test_a_partly_defined_statement_needs_a_person(self):
        result = config.compare({config.EXTRA: "if (x()) { define('A', 1); define('B', 2); }"}, {config.EXTRA: "define('A', 9);"})
        self.assertEqual((result['conflict'], result['hidden']), (['A', 'B'], []))
        self.assertTrue(config.blocking(result))


@unittest.skipUnless(shutil.which('docker') and not subprocess.run(['docker', 'compose', 'version'], capture_output=True).returncode,
                     'Docker Compose is not installed')
class Overrides(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.env = self.base / '.env'
        self.env.write_text('DANK_WP_DB_PASSWORD=synthetic-db\nDANK_WP_DB_ROOT_PASSWORD=synthetic-root\nDANK_MP_CASH_ENABLED=1\n'
                            f'DANK_MP_CASH_COMPLETION_POLICY=cash-standing\nDANK_MP_CASH_COMPLETION_KEY={KEY}\n')
        self.files = [config.CANONICAL]
        (self.base / 'docker').write_text(f'''#!/usr/bin/env bash
if [[ "$1" == compose ]]; then exec {shutil.which('docker')} "$@"; fi
case "$*" in
 *config_files*) cat {self.base}/label ;;
 *working_dir*) echo {ROOT}/docker ;;
 *compose.project*) echo dank-store-test ;;
 *) exit 9 ;;
esac
''')
        (self.base / 'docker').chmod(0o755)
        environment = mock.patch.dict(os.environ, {'PATH': f'{self.base}:' + os.environ['PATH']})
        environment.start()
        self.addCleanup(environment.stop)
        places = mock.patch.object(config, 'VOLATILE', ('/run',))  # the test directory may be in /tmp
        places.start()
        self.addCleanup(places.stop)

    def override(self, extra, name='override.json', **environment):
        path = self.base / name
        values = {**environment, config.EXTRA: extra}
        path.write_text(json.dumps({'services': {config.SERVICE: {'environment': {k: v.replace('$', '$$') for k, v in values.items()}}}}))
        self.files.append(path)
        return path

    def command(self, *args):
        (self.base / 'label').write_text(','.join(map(str, self.files)))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = config.main([*map(str, args), '--direct-docker', '--env-file', str(self.env)])
        for secret in (KEY, 'synthetic-db', 'synthetic-root', 'cash-standing'):
            self.assertNotIn(secret, out.getvalue())
        return code, out.getvalue()

    def older(self):
        """The configuration before automatic cash completion was added."""
        kept = [s for s in config.statements(canonical_extra()) if 'CASH_COMPLETION' not in s]
        return '\n'.join(kept) + "\ndefine('WP_MEMORY_LIMIT', '$pecial');\n"

    def test_no_override_and_an_equal_override_pass(self):
        self.assertEqual(self.command('check')[0], 0)
        self.override(canonical_extra())
        self.assertEqual(self.command('check')[0], 0)

    def test_hidden_setting_is_found_and_reconciled(self):
        first = self.override(self.older())
        code, out = self.command('check')
        self.assertEqual(code, 1)
        for name in CASH:
            self.assertIn(f'HIDDEN by an override: {name}\n', out)
        self.assertIn('only in an override, so not part of a restore: WP_MEMORY_LIMIT', out)
        original, output = first.read_bytes(), self.base / 'reconciled.json'
        self.assertEqual(self.command('reconcile', '--output', output)[0], 0)
        self.assertEqual((output.stat().st_mode & 0o777, first.read_bytes()), (0o600, original))
        environment = json.loads(output.read_text())['services'][config.SERVICE]['environment']
        self.assertEqual(list(environment), [config.EXTRA])
        self.assertIn("'$$pecial'", environment[config.EXTRA])
        self.files.append(output)
        self.assertEqual(self.command('check')[0], 0)
        with self.assertRaisesRegex(config.ConfigError, 'Nothing is hidden'):
            self.command('reconcile', '--output', self.base / 'again.json')

    def test_reconcile_never_overwrites_and_refuses_unsafe_places(self):
        self.override(self.older())
        existing = self.base / 'existing.json'
        existing.write_text('kept')
        for output in (existing, Path('relative.json'), ROOT / 'override.json', Path('/run/override.json')):
            with self.subTest(output), self.assertRaises(config.ConfigError):
                self.command('reconcile', '--output', output)
        self.assertEqual(existing.read_text(), 'kept')
        self.assertFalse((ROOT / 'override.json').exists())

    def test_setting_pinned_by_an_old_override(self):
        self.override(canonical_extra(), DANK_MP_CASH_ENABLED='0', DANK_WP_OLD='x')
        code, out = self.command('check')
        self.assertEqual(code, 1)
        self.assertIn('DIFFERS from .env: DANK_MP_CASH_ENABLED', out)
        self.assertIn('not part of a restore: DANK_WP_OLD', out)

    def test_other_definition_of_the_same_constant_is_reported_only(self):
        self.override(canonical_extra().replace("define('DISALLOW_FILE_EDIT', true);", "if (!defined('DISALLOW_FILE_EDIT')) define('DISALLOW_FILE_EDIT', true);"))
        code, out = self.command('check')
        self.assertEqual(code, 0)
        self.assertIn('defined differently by an override: DISALLOW_FILE_EDIT', out)

    def test_missing_or_empty_file(self):
        self.files.append(self.base / 'gone.json')
        with self.assertRaisesRegex(config.ConfigError, 'missing, empty or not readable'):
            self.command('check')

    def test_deployment_stops_before_any_change(self):
        """deploy_wordpress.sh runs the check before it prepares files or recreates the container."""
        self.override(self.older())
        self.command('check')  # writes the label
        text = (self.base / 'docker').read_text().replace(' *config_files*)', ' *State.Running*) echo true ;;\n *config_files*)')
        (self.base / 'docker').write_text(text)
        result = subprocess.run(['bash', ROOT / 'scripts/deploy_wordpress.sh', '--skip-http', '--env-file', self.env],
                                env={**os.environ, 'DANK_WP_DOCKER_DIRECT': '1'}, text=True, capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn('nothing was changed', result.stderr)
        self.assertIn(CASH[0], result.stdout)
        self.assertNotIn('[2/5]', result.stdout)


class RootOnlyFiles(unittest.TestCase):
    def test_verifier_reads_the_file_list_with_the_docker_privilege(self):
        """A root-only override used to end the verifier with an unexplained failure unless it ran as root."""
        source = config.CANONICAL
        actual = {'Config': {'Labels': {'com.docker.compose.project.config_files': f'{source},/etc/rootedops/override.json'}}}
        with mock.patch.object(config.subprocess, 'run', return_value=mock.Mock(returncode=0)) as run:
            files = production.compose_files(actual, source, ['sudo', 'docker'])
        self.assertEqual(files, [source, Path('/etc/rootedops/override.json')])
        self.assertEqual(run.call_args.args[0], ['sudo', 'test', '-s', '/etc/rootedops/override.json'])
        with self.assertRaises(config.ConfigError):
            production.compose_files({'Config': {'Labels': {'com.docker.compose.project.config_files': '/missing.yml'}}}, source)
        with self.assertRaises(ValueError):
            production.compose_files({'Config': {'Labels': {'com.docker.compose.project.config_files': '/etc/hostname'}}}, source)


if __name__ == '__main__':
    unittest.main()
