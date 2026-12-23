import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations' / 'commerce'))
import private_config  # noqa: E402


class PrivateConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_ordinary_0600_and_0400_files_pass(self):
        cfg = self.root / 'commerce-order.json'
        cfg.write_text('{"site_key": "danks.store"}')
        for mode in (0o600, 0o400):
            os.chmod(cfg, mode)
            self.assertEqual(
                private_config.read_private_json(cfg, expected_credential_names={'commerce-order.json'}),
                {'site_key': 'danks.store'},
            )

    def test_ordinary_group_or_world_readable_files_and_symlinks_fail(self):
        cfg = self.root / 'commerce-order.json'
        cfg.write_text('{"site_key": "danks.store"}')
        for mode in (0o440, 0o640, 0o644, 0o660, 0o604):
            os.chmod(cfg, mode)
            with self.assertRaises(ValueError):
                private_config.read_private_json(cfg, expected_credential_names={'commerce-order.json'})
        os.chmod(cfg, 0o600)
        link = self.root / 'symlink.json'
        link.symlink_to(cfg)
        with self.assertRaises(OSError):
            private_config.read_private_json(link, expected_credential_names={'symlink.json'})

    def test_spoofed_credentials_directory_env_is_rejected(self):
        cfg = self.root / 'commerce-order.json'
        cfg.write_text('{"site_key": "danks.store"}')
        os.chmod(cfg, 0o440)
        with patch.dict(os.environ, {'CREDENTIALS_DIRECTORY': str(self.root)}):
            with self.assertRaises(ValueError):
                private_config.read_private_json(cfg, expected_credential_names={'commerce-order.json'})

    def test_verified_systemd_credential_chain_is_accepted_and_wrong_name_rejected(self):
        fake_root = self.root / 'credentials'
        unit_dir = fake_root / 'rootedops-order-operator.service'
        unit_dir.mkdir(parents=True)
        cfg = unit_dir / 'commerce-order.json'
        cfg.write_text('{"ok": true}')
        os.chmod(cfg, 0o440)
        fake_file_stat = os.stat_result((stat.S_IFREG | 0o440, 0, 0, 1, 0, 0, 12, 0, 0, 0))
        fake_dir_stat = os.stat_result((stat.S_IFDIR | 0o550, 0, 0, 2, 0, 0, 0, 0, 0, 0))
        fake_parent_stat = os.stat_result((stat.S_IFDIR | 0o755, 0, 0, 2, 0, 0, 0, 0, 0, 0))

        def fake_lstat(p):
            return fake_dir_stat if p == unit_dir else fake_parent_stat

        with patch.object(private_config, 'SYSTEMD_CREDENTIALS_ROOT', fake_root), \
                patch.dict(os.environ, {'CREDENTIALS_DIRECTORY': str(unit_dir)}), \
                patch.object(Path, 'lstat', fake_lstat):
            self.assertTrue(private_config.is_systemd_credential(
                cfg, fake_file_stat, expected_names={'commerce-order.json'}))
            self.assertFalse(private_config.is_systemd_credential(
                cfg, fake_file_stat, expected_names={'other.json'}))


if __name__ == '__main__':
    unittest.main()
