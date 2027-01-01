import contextlib
import io
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import legacy_hostnames as hostnames  # noqa: E402

OLD = 'danks' + '.store'  # assembled, so that this file needs no inventory entries


class LegacyHostnames(unittest.TestCase):
    def names(self, text):
        return [name for _, name in hostnames.find(text, OLD)]

    def test_no_new_names_in_this_repository(self):
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            result = hostnames.check(hostnames.load())
        self.assertEqual(result, 0, errors.getvalue())

    def test_names_are_found_in_every_notation(self):
        self.assertEqual(self.names(f'https://a.{OLD}/x "${{HOST:-b.{OLD}}}" *.{OLD} owner@{OLD} C.{OLD.upper()}:443'),
                         [f'a.{OLD}', f'b.{OLD}', OLD, OLD, f'c.{OLD}'])
        self.assertEqual(self.names(f'not{OLD} {OLD}.example.invalid my-{OLD} x.{OLD}s'), [])

    def test_a_new_name_fails_with_its_place(self):
        with mock.patch.object(hostnames, 'usage', return_value={f'new.{OLD}': {'docker/x.yml': 3}}), \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(hostnames.check(hostnames.load()), 1)
        self.assertIn(f'docker/x.yml:3: new.{OLD}', errors.getvalue())

    def test_installed_files_show_settings_but_no_values(self):
        with TemporaryDirectory() as directory:
            base = Path(directory)
            (base / '.env').write_text(f'# note\nAPI_URL=https://user:secret-value@auth.{OLD}/token=secret-value\n')
            (base / 'site.conf').write_text(f'server {{\n  server_name new.{OLD};\n}}\n')
            with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(hostnames.main(['installed', str(base / '.env')]), 0)
                self.assertEqual(hostnames.main(['installed', str(base)]), 1)  # the unknown name
                self.assertEqual(hostnames.main(['installed', str(base / 'missing')]), 1)
        text = out.getvalue()
        self.assertIn(f'.env:2: auth.{OLD} (API_URL)', text)
        self.assertIn(f'site.conf:2: new.{OLD} (server_name) NOT IN THE INVENTORY', text)
        self.assertNotIn('secret-value', text)


if __name__ == '__main__':
    unittest.main()
