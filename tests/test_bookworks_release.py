"""Release selection, validation and command guards. WordPress behaviour is in bookworks_original_html_acceptance.py."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'tests')]
import bookworks_fixture as fixture  # noqa: E402
import bookworks_original_html as tool  # noqa: E402
import bookworks_release as releases  # noqa: E402

A, B = 'a' * 40, 'b' * 40


class Case(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()

    def edit(self, path, **changes):
        fixture.write(path, {**json.loads(path.read_text()), **changes})

    def refused(self, text, call, *args):
        with self.assertRaises(releases.ReleaseError) as caught:
            call(*args)
        self.assertIn(text, str(caught.exception))


class Selection(Case):
    def test_any_publication_and_profile_by_revision(self):
        first = fixture.release(self.root, 'river-guide', 'one', A)
        self.assertEqual(releases.resolve(self.root, 'river-guide', 'public-introduction'), first)
        second = fixture.release(self.root, 'river-guide', 'two', B)
        other = fixture.release(self.root, 'hill-guide', 'three', B, profile='summary')
        self.refused('2 releases exist', releases.resolve, self.root, 'river-guide', 'public-introduction')
        self.assertEqual(releases.resolve(self.root, 'river-guide', 'public-introduction', B), second)
        self.assertEqual(releases.resolve(self.root, 'hill-guide', 'summary', B), other)
        self.refused('full 40-character', releases.resolve, self.root, 'river-guide', 'public-introduction', 'bbbb')
        self.refused('valid --publication', releases.resolve, self.root, '../river-guide', 'public-introduction')
        self.refused('valid --publication', releases.resolve, self.root, None, None)

    def test_a_release_link_cannot_leave_the_root(self):
        outside = fixture.release(self.root / 'elsewhere', 'river-guide', 'one', A)
        parent = self.root / 'store/river-guide/wordpress-original-html/public-introduction'
        parent.mkdir(parents=True)
        (parent / A).symlink_to(outside)
        self.refused('outside the artifact root', releases.resolve, self.root / 'store', 'river-guide', 'public-introduction', A)

    def test_one_setting_for_every_adapter(self):
        env_file = self.root / '.env'
        env_file.write_text(f'OTHER=x\nBOOKWORKS_ARTIFACT_ROOT="{self.root}"\n')
        with mock.patch.dict(os.environ):
            os.environ.pop('BOOKWORKS_ARTIFACT_ROOT', None)
            self.assertEqual(releases.artifact_root(env_file=env_file), self.root)
            self.refused('Set BOOKWORKS_ARTIFACT_ROOT', releases.artifact_root, None, self.root / 'missing')
            self.refused('not an available directory', releases.artifact_root, '/nonexistent/releases')
        native = fixture.release(self.root, 'river-guide', 'one', A, style='wordpress')
        result = subprocess.run([sys.executable, ROOT / 'scripts/bookworks_release.py', '--style', 'wordpress-native', '--publication',
                                 'river-guide', '--profile', 'public-introduction'], text=True, capture_output=True,
                                env={**os.environ, 'BOOKWORKS_ARTIFACT_ROOT': str(self.root)})
        self.assertEqual(result.stdout.strip(), str(native), result.stderr)


class Validation(Case):
    def setUp(self):
        super().setUp()
        self.release = fixture.release(self.root, 'river-guide', 'one', A)

    def test_valid_release(self):
        identity, html = releases.validate_original_html(self.release)
        self.assertEqual((identity['key'], identity['slug'], identity['source_commit'], identity['media_assets']),
                         ('river-guide:public-introduction', 'river-guide', A, 1))
        self.assertEqual(identity['sha256'], fixture.digest(html))
        self.assertEqual(identity['relative_references'], [])

    def test_every_changed_part_is_refused(self):
        cases = {
            'differs from its approval': lambda r: (r / 'original-html/river-guide.html').write_bytes(b'changed'),
            'Payload checksum': lambda r: self.edit(r / 'wordpress.json', title='changed'),
            'Media manifest checksum': lambda r: self.edit(r / 'media/manifest.json', assets=[]),
            'Media checksum mismatch': lambda r: (r / 'media/assets/cover.png').write_bytes(b'changed'),
            'The release is not approved': lambda r: self.edit(r / 'approval.json', approval='pending-review'),
            'original HTML is not approved': lambda r: self.edit(r / 'original-html-approval.json', approval='pending-review'),
            'other provenance': lambda r: self.edit(r / 'original-html-approval.json', source_commit=B),
            'another publication': lambda r: self.edit(r / 'approval.json', publication_key='hill-guide:summary'),
            'another source commit': lambda r: self.edit(r / 'approval.json', source_commit=B),
            'another slug': lambda r: self.edit(r / 'approval.json', wordpress_slug='hill-guide'),
            'Missing release file: original-html-approval.json': lambda r: (r / 'original-html-approval.json').unlink(),
            'exactly one packaged HTML file': lambda r: (r / 'original-html/second.html').write_bytes(b'x'),
            'directory name differs': lambda r: r.rename(r.with_name(B)),
        }
        for number, (message, change) in enumerate(cases.items()):
            with self.subTest(message):
                base = self.root / str(number)
                release = fixture.release(base, 'river-guide', 'one', A)
                change(release)
                self.refused(message, releases.validate_original_html, release if release.exists() else release.with_name(B))

    def test_relative_files_are_reported(self):
        self.assertEqual(releases.relative_references(
            b'<img alt="" src="images/a.png"><link href="style.css"><img src="data:image/png;base64,x"><a href="next.html">'
            b'<script src="https://example.org/x.js"></script>'), ['images/a.png', 'style.css'])


class Commands(Case):
    def run_script(self, name, *args):
        return subprocess.run(['bash', ROOT / 'scripts' / name, *map(str, args)], text=True, capture_output=True,
                              env={**os.environ, 'PATH': f'{self.root}:' + os.environ['PATH']})

    def setUp(self):
        super().setUp()
        self.release = fixture.release(self.root, 'river-guide', 'one', A)
        (self.root / 'sudo').write_text(f'#!/bin/sh\necho called >> {self.root}/calls\n')  # never reaches Docker
        (self.root / 'sudo').chmod(0o755)

    def test_draft_command_cannot_change_a_published_page(self):
        for arguments in (['--mode', 'promote'], ['--mode=rollback'], ['--mode', 'check', '--mode', 'promote'], ['--mod', 'promote']):
            with self.subTest(arguments):
                result = self.run_script('deploy_bookworks_original_html.sh', '--release', self.release, *arguments)
                self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.run_script('promote_bookworks_original_html.sh', '--mode', 'stage', '--release', self.release).returncode, 2)
        self.assertFalse((self.root / 'calls').exists())

    def test_invalid_or_offline_checks_never_contact_wordpress(self):
        self.assertEqual(self.run_script('deploy_bookworks_original_html.sh', '--release', self.release, '--offline').returncode, 0)
        (self.release / 'original-html/river-guide.html').write_bytes(b'changed')
        result = self.run_script('promote_bookworks_original_html.sh', '--mode', 'promote', '--release', self.release)
        self.assertIn('Refused: The original HTML differs', result.stderr)
        self.assertFalse((self.root / 'calls').exists())

    def test_option_guards(self):
        release = ['--release', str(self.release)]
        sha = '0' * 64
        for arguments, message in (
                (['--mode', 'rollback', *release], '--to-sha'),
                (['--mode', 'promote', '--to-sha', sha, *release], '--to-sha'),
                (['--mode', 'adopt', '--live-sha', sha, *release], '--page-id'),
                (['--mode', 'adopt', '--page-id', '41', *release], '--live-sha'),
                (['--mode', 'promote', '--update-plugin', *release], '--update-plugin'),
                (['--mode', 'check', '--key', 'a:b', '--slug', 'a'], 'only for rollback'),
                (['--style', 'wordpress-native', *release], 'original-html style'),
                (['--script', 'other.sh', *release], 'original-html style'),
                (['--operator', 'a b', *release], '--operator')):
            with self.subTest(arguments):
                self.refused(message, tool.parse, arguments)


if __name__ == '__main__':
    unittest.main()
