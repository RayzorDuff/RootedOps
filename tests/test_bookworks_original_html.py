"""The lifecycle helper, unmodified, against a small fake WordPress. Needs the PHP command line."""
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bookworks_lifecycle_cases import LifecycleCases, ROOT  # noqa: E402

SHIM = '''#!/usr/bin/env bash
[[ "$1 $2" == "docker exec" ]] || { echo "unexpected command" >&2; exit 90; }
shift 2
[[ "$1" != -i ]] || shift
[[ "$1" == docker-rootedpsyche-wordpress-1 ]] || { echo "unexpected container" >&2; exit 90; }
shift
site=SITE
exec "${@//\\/var\\/www\\/html/$site}"
'''


@unittest.skipUnless(shutil.which('php'), 'PHP is not installed')
class FakeWordPress(LifecycleCases, unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        site = base / 'site'
        (site / 'wp-admin/includes').mkdir(parents=True)
        (site / 'wp-admin/includes/plugin.php').write_text('<?php')
        (site / 'wp-content/plugins').mkdir(parents=True)
        shutil.copy(ROOT / 'tests/fixtures/bookworks/wp-load.php', site)
        (base / 'sudo').write_text(SHIM.replace('SITE', str(site)))
        (base / 'sudo').chmod(0o755)
        environment = mock.patch.dict(os.environ, {'PATH': f'{base}:' + os.environ['PATH']})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('BOOKWORKS_WORDPRESS_CONTAINER', None)
        super().setUp()


if __name__ == '__main__':
    unittest.main()
