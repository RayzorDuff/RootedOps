"""The shared ERPNext site files stay readable while Compose starts services (#377)."""
import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
SERVICES = yaml.safe_load((ROOT / 'docker/docker-compose.yml').read_text())['services']
BENCH = '/home/frappe/frappe-bench'
ENVIRONMENT = {
    'ERPNEXT_DB_HOST': 'db.test', 'ERPNEXT_DB_PORT': '3306',
    'ERPNEXT_REDIS_CACHE_HOST': 'cache.test', 'ERPNEXT_REDIS_CACHE_PORT': '6379',
    'ERPNEXT_REDIS_QUEUE_HOST': 'queue.test', 'ERPNEXT_REDIS_QUEUE_PORT': '6379',
}
EXPECTED = {
    'db_host': 'db.test', 'db_port': 3306, 'redis_cache': 'redis://cache.test:6379',
    'redis_queue': 'redis://queue.test:6379', 'redis_socketio': 'redis://queue.test:6379',
    'socketio_port': 9000, 'webserver_host': 'erpnext-backend', 'webserver_port': 8000,
}


def configurator(bench):
    """The configurator's script as Compose would pass it, for a bench in a temporary directory."""
    script = re.sub(r'(?<!\$)\$\{(\w+)(?::-([^}]*))?\}',
                    lambda m: ENVIRONMENT.get(m[1], m[2] or ''), SERVICES['erpnext-configurator']['command'][0])
    return script.replace('$$', '$').replace(BENCH, str(bench))


class SiteConfig(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.bench = Path(directory.name)
        (self.bench / 'sites').mkdir()
        self.config = self.bench / 'sites/common_site_config.json'
        self.apps = self.bench / 'sites/apps.txt'

    def run_configurator(self):
        return subprocess.run(['bash', '-c', configurator(self.bench)], cwd=self.bench, capture_output=True, text=True)

    def configure(self):
        result = self.run_configurator()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_old_way_of_writing_shows_a_reader_an_empty_file(self):
        # What `bench set-config` does: open for writing, which empties the file, then write.
        self.config.write_text('{"db_host": "db.test"}')
        with open(self.config, 'w') as writer:
            with self.assertRaisesRegex(json.JSONDecodeError, r'line 1 column 1 \(char 0\)'):
                json.loads(self.config.read_text())
            writer.write('{}')

    def test_a_change_replaces_the_file_and_never_empties_it(self):
        before = '{"db_host": "old", "encryption": "kept"}'
        self.config.write_text(before)
        self.config.chmod(0o640)
        self.apps.write_text('frappe\n')
        # A handle on the old file sees any write made in place.
        with open(self.config) as config, open(self.apps) as apps:
            self.configure()
            self.assertEqual((config.read(), apps.read()), (before, 'frappe\n'))
        self.assertEqual(json.loads(self.config.read_text()), dict(EXPECTED, encryption='kept'))
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o640)
        self.assertEqual(sorted(p.name for p in (self.bench / 'sites').iterdir()),
                         ['apps.txt', 'assets', 'common_site_config.json'])

    def test_running_again_touches_nothing(self):
        (self.bench / 'assets').mkdir()
        self.configure()
        paths = (self.config, self.apps, self.bench / 'sites/assets')
        before = [(p.lstat().st_ino, p.lstat().st_mtime_ns) for p in paths]
        self.configure()
        self.assertEqual([(p.lstat().st_ino, p.lstat().st_mtime_ns) for p in paths], before)
        self.assertEqual((self.bench / 'sites/assets').readlink(), self.bench / 'assets')

    def test_a_fresh_site_volume_is_configured(self):
        self.configure()
        self.assertEqual(json.loads(self.config.read_text()), EXPECTED)
        self.assertEqual(self.apps.read_text().split()[-1], 'rootedops_commerce')

    def test_an_invalid_file_fails_and_is_kept(self):
        self.config.write_text('{"encryption": ')
        self.assertNotEqual(self.run_configurator().returncode, 0)
        self.assertEqual(self.config.read_text(), '{"encryption": ')

    def test_the_bootstrap_waits_for_complete_json(self):
        text = (ROOT / 'docker/erpnext-bootstrap.sh').read_text()
        functions = text[text.index('wait_for_file()'):text.index('ensure_common_site_config_value()')]

        def wait():
            return subprocess.run(['bash', '-c', f'set -euo pipefail\n{functions}\nwait_for_file "$0" 0 valid_json',
                                   str(self.config)], capture_output=True).returncode
        self.assertNotEqual(wait(), 0)
        self.config.write_text('')
        self.assertNotEqual(wait(), 0)
        self.config.write_text('{}')
        self.assertEqual(wait(), 0)


class StartOrder(unittest.TestCase):
    def test_the_backend_waits_for_the_configurator_to_finish(self):
        done = {'condition': 'service_completed_successfully'}
        self.assertEqual(SERVICES['erpnext-backend']['depends_on']['erpnext-configurator'], done)
        self.assertEqual(SERVICES['erpnext-configurator']['depends_on']['erpnext-apps-init'], done)
        # Every other service that mounts the sites follows the backend, or the configurator itself.
        for name, service in SERVICES.items():
            if name in ('erpnext-configurator', 'erpnext-backend'):
                continue
            if any(str(v).startswith('erpnext_sites:') for v in service.get('volumes', [])):
                self.assertIn('erpnext-backend', service['depends_on'], name)

    def test_scripts_start_application_services_without_dependencies(self):
        """`compose start` and a plain `up` of one service also run its one-shot dependencies."""
        for path in ('erpnext/deploy.sh', 'scripts/payroll_release_image_acceptance.sh',
                     'scripts/erpnext_parity_acceptance.sh'):
            text = (ROOT / path).read_text()
            self.assertNotRegex(text, r'(?i)"\$\{compose\[@\]\}" start ', path)
        acceptance = (ROOT / 'scripts/payroll_release_image_acceptance.sh').read_text()
        self.assertIn('up -d --no-build --no-deps "${WORKERS[@]}"', acceptance)


if __name__ == '__main__':
    unittest.main()
