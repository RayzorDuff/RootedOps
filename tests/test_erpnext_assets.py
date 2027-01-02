"""The asset checker fails on anything missing, stale or altered (#369)."""
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import erpnext_assets_check as check


class AssetCheckTests(unittest.TestCase):
    def bench(self, folder):
        bench = Path(folder)
        for path in ('image-assets', 'sites/assets', 'apps/hrms/hrms/www'):
            (bench / path).mkdir(parents=True)
        url = '/assets/hrms/dist/js/hrms.bundle.A.js'
        (bench / 'apps/hrms/hrms/www/hrms.html').write_text('page')
        (bench / 'image-assets/required.json').write_text(json.dumps(
            {'files': {url: hashlib.sha256(b'bundle').hexdigest()},
             'pages': {'hrms.html': hashlib.sha256(b'page').hexdigest()}}))
        for path in ('image-assets/assets.json', 'sites/assets/assets.json'):
            (bench / path).write_text(json.dumps({'hrms.bundle.js': url}))
        return bench

    def served(self, body):
        return lambda request, timeout: io.BytesIO(body)

    def test_exact_assets_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            problems, counts = check.check('site', self.bench(folder), opener=self.served(b'bundle'))
            self.assertEqual(([], {'hrms': 1}), (problems, counts))

    def test_missing_altered_and_stale_assets_fail(self):
        def missing(request, timeout):
            raise OSError('404')
        with tempfile.TemporaryDirectory() as folder:
            bench = self.bench(folder)
            self.assertEqual(1, len(check.check('site', bench, opener=missing)[0]))
            self.assertEqual(1, len(check.check('site', bench, opener=self.served(b'other'))[0]))
            (bench / 'sites/assets/assets.json').write_text('{}')
            (bench / 'apps/hrms/hrms/www/hrms.html').write_text('older page')
            self.assertEqual(2, len(check.check('site', bench, opener=self.served(b'bundle'))[0]))

    def test_an_image_without_a_manifest_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertTrue(check.check('site', Path(folder))[0])


if __name__ == '__main__':
    unittest.main()
