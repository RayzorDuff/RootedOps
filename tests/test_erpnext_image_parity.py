import json
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import erpnext_image_parity as parity  # noqa: E402


def write(base, files):
    for name, text in files.items():
        path = base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


class Fake(parity.Host):
    """Directories stand in for the image and each container's mounted apps."""

    def __init__(self, root, places, running_image='sha256:new'):
        super().__init__(root)
        self.places, self.running_image = places, running_image

    def hashes(self, place, apps):
        output = subprocess.run([sys.executable, '-c', parity.HASH, str(self.places[place]), *apps],
                                capture_output=True, text=True, check=True).stdout
        return json.loads(output)

    def image_hashes(self, image, apps):
        return self.hashes('image', apps)

    def service_hashes(self, container, apps):
        return self.hashes('volume', apps)

    volume_version = '16.14.0'

    def image_versions(self, image):
        return {'frappe': '16.14.0'}

    def service_versions(self, container):
        return {'frappe': self.volume_version}

    def inspect(self, container):
        return {'State': {'Running': True}, 'Image': self.running_image}

    def image(self, reference):
        return {'id': 'sha256:new', 'repo_digests': [], 'source_revision': None, 'base_image': None}


class ParityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.repo = self.base / 'repo'
        self.source = {'rootedops_commerce/hooks.py': 'two\n', 'rootedops_commerce/new.py': 'new\n'}
        write(self.repo / 'erpnext/apps', self.source)
        for command in (['init', '-q'], ['add', '-A'],
                        ['-c', 'user.name=t', '-c', 'user.email=t@localhost', 'commit', '-qm', 'x']):
            subprocess.run(['git', '-C', str(self.repo), *command], check=True)

    def report(self, image, volume, **options):
        write(self.base / 'image', image)
        write(self.base / 'volume', volume)
        host = Fake(self.repo, {'image': self.base / 'image', 'volume': self.base / 'volume'}, **options)
        return parity.report(host, 'tag', apps=('rootedops_commerce',))

    def test_parity_ignores_generated_files_only(self):
        generated = {'rootedops_commerce/__pycache__/hooks.pyc': 'x', 'rootedops_commerce/public/dist/a.js': 'x'}
        result = self.report(self.source, {**self.source, **generated})
        self.assertEqual(result['problems'], [])
        self.assertEqual(set(result['locations']), {'persistent-image', *parity.SERVICES})

    def test_a_stale_image_behind_a_current_volume_is_reported_file_by_file(self):
        result = self.report({'rootedops_commerce/hooks.py': 'one\n'}, self.source)
        difference = result['locations']['persistent-image']['difference']
        self.assertEqual(difference['changed'], ['rootedops_commerce/hooks.py'])
        self.assertEqual(difference['missing'], ['rootedops_commerce/new.py'])
        self.assertEqual(len(result['problems']), 1)

    def test_leftover_files_and_an_old_service_image_fail(self):
        result = self.report(self.source, {**self.source, 'rootedops_commerce/removed.py': 'x'},
                             running_image='sha256:old')
        self.assertTrue(any('runs image' in p for p in result['problems']))
        self.assertEqual(result['locations']['erpnext-backend']['difference']['extra'],
                         ['rootedops_commerce/removed.py'])

    def test_a_volume_running_another_platform_version_than_the_image_fails(self):
        with unittest.mock.patch.object(Fake, 'volume_version', '16.65.0'):
            result = self.report(self.source, self.source)
        self.assertEqual(result['problems'], ['platform frappe: volume runs 16.65.0, image holds 16.14.0'])

    def test_uncommitted_edits_are_never_the_expected_source(self):
        write(self.repo / 'erpnext/apps', {'rootedops_commerce/hooks.py': 'local edit\n'})
        self.assertEqual(self.report(self.source, self.source)['problems'], [])

    def test_sync_refuses_without_one_identifiable_apps_volume(self):
        host = parity.Host(self.repo, run=lambda *a, **k: SimpleNamespace(
            returncode=0, stdout=json.dumps([{'Mounts': []}]), stderr=''))
        with self.assertRaisesRegex(parity.Refused, 'apps volume'):
            parity.sync(host, 'tag', ('rootedops_commerce',))


if __name__ == '__main__':
    unittest.main()
