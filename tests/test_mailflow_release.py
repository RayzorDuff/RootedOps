from pathlib import Path
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import mailflow_release as release


class MailFlowReleaseTests(unittest.TestCase):
    sha = 'a' * 40
    backend = 'ghcr.io/rayzorduff/mailflow-backend@sha256:' + '1' * 64
    frontend = 'ghcr.io/rayzorduff/mailflow-frontend@sha256:' + '2' * 64

    def config(self, backend, frontend):
        return {'services': {'mailflow-backend': {'image': backend}, 'mailflow-frontend': {'image': frontend}}}

    def test_preserves_matched_official_defaults(self):
        refs = release.validate_config(self.config('ghcr.io/maathimself/mailflow-backend:4.5.1', 'ghcr.io/maathimself/mailflow-frontend:4.5.1'))
        self.assertEqual(len(refs), 2)

    def test_refuses_half_pairs_mutable_tags_and_version_mismatch(self):
        for pair in [(self.backend, ''), ('', self.frontend), ('custom/backend:v1', 'custom/frontend:v1')]:
            with self.subTest(pair=pair), self.assertRaises(ValueError):
                release.validate_pair(*pair, immutable=True)
        for pair in [(self.backend, 'ghcr.io/maathimself/mailflow-frontend:4.5.1'),
                     ('ghcr.io/maathimself/mailflow-backend:4.5.2', 'ghcr.io/maathimself/mailflow-frontend:4.5.1')]:
            with self.assertRaises(ValueError):
                release.validate_config(self.config(*pair), self.sha)

    def test_requires_explicit_revision_for_immutable_pair(self):
        with self.assertRaises(ValueError):
            release.validate_config(self.config(self.backend, self.frontend))
        self.assertEqual(release.validate_config(self.config(self.backend, self.frontend), self.sha)['backend'], self.backend)

    def test_rejects_mislabeled_missing_digest_or_wrong_platform(self):
        image = {'Id': 'sha256:' + '3' * 64, 'Os': 'linux', 'Architecture': 'amd64',
                 'RepoDigests': [self.backend], 'Config': {'Labels': {'org.opencontainers.image.revision': self.sha, 'org.rootedops.image.node-base': 'node@sha256:' + 'a' * 64}}}
        self.assertEqual(release.image_record('backend', self.backend, image, self.sha)['platform'], 'linux/amd64')
        for changed in [{'Config': {'Labels': {}}}, {'RepoDigests': []}, {'Os': 'windows'}]:
            with self.assertRaises(ValueError):
                release.image_record('backend', self.backend, dict(image, **changed), self.sha)

    def test_pair_rejects_platform_or_node_base_mismatch(self):
        backend = {'platform': 'linux/amd64', 'base_images': {'node': 'node@sha256:' + '1' * 64}}
        frontend = {'platform': 'linux/amd64', 'base_images': {'node': 'node@sha256:' + '1' * 64}}
        release.validate_records({'backend': backend, 'frontend': frontend})
        for changed in [{'platform': 'linux/arm64'}, {'base_images': {'node': 'node@sha256:' + '2' * 64}}]:
            with self.assertRaises(ValueError):
                release.validate_records({'backend': backend, 'frontend': dict(frontend, **changed)})

    def test_restore_clears_only_mailflow_transient_state(self):
        from unittest.mock import Mock
        from full_restore import Recovery
        recovery = object.__new__(Recovery)
        recovery.dc = Mock()
        recovery.clear_mailflow_transient('other-postgres', 'test', 'test')
        recovery.dc.assert_not_called()
        recovery.clear_mailflow_transient('mailflow-postgres', 'mailflow', 'mailflow')
        command = recovery.dc.call_args.args
        self.assertEqual(command[:4], ('core', 'exec', '-T', 'mailflow-postgres'))
        self.assertIn('TRUNCATE TABLE sessions, kv_store;', command[-1])
        self.assertNotIn('TRUNCATE TABLE email_accounts', command[-1])

    def test_existing_recovery_contract_covers_both_custom_mailflow_images(self):
        from recovery_bundle import select_images
        ids = ['sha256:' + '1' * 64, 'sha256:' + '2' * 64]
        inventory = {'services': [{'project': 'core', 'service': 'mailflow-' + c, 'image_id': i} for c, i in zip(('backend', 'frontend'), ids)], 'required_payloads': []}
        images = [{'Id': i, 'Size': 4096, 'Os': 'linux', 'Architecture': 'amd64', 'RepoDigests': []} for i in ids]
        select_images(inventory, images, lambda _: {})
        self.assertEqual(inventory['image_summary']['archived_images'], 2)
        self.assertIsNotNone(inventory['image_archive'])


if __name__ == '__main__':
    unittest.main()
