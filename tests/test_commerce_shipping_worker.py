import os
from pathlib import Path
import stat
import tempfile
import unittest

from scripts.commerce_shipping_worker_env import KEYS, project

ROOT = Path(__file__).resolve().parents[1]
DOTENV = 'MP_SHIPPING_DATABASE_URL=synthetic-dsn\nMP_SHIPPING_USPS_ENVIRONMENT=tem\n'


class ShippingWorkerTests(unittest.TestCase):
    def test_projection_only_copies_worker_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / '.env'
            result = Path(directory) / 'shipping.env'
            source.write_text(DOTENV + 'MP_SHIPPING_WORKER_PASSWORD=excluded\n'
                              'MP_SHIPPING_PRINT_API_KEY=excluded\n'
                              'MP_SHIPPING_USPS_MASTER_MID=excluded\n')
            source.chmod(0o600)
            project(source, result)
            self.assertEqual(result.read_text(), DOTENV)
            self.assertEqual(stat.S_IMODE(result.stat().st_mode), 0o600)
            source.write_text(DOTENV + DOTENV)
            with self.assertRaisesRegex(ValueError, 'Duplicate'):
                project(source, result)
            self.assertEqual(result.read_text(), DOTENV)
            source.chmod(0o644)
            with self.assertRaisesRegex(ValueError, 'Private'):
                project(source, result)

    def test_worker_defaults_and_restore_gates(self):
        config = dict(line.split('=', 1) for line in (ROOT / '.env.example').read_text().splitlines()
                      if line.startswith('MP_SHIPPING_') and '=' in line)
        self.assertEqual(config['MP_SHIPPING_USPS_ENABLED'], 'false')
        self.assertEqual(config['MP_SHIPPING_USPS_PRODUCTION_AUTHORIZED'], 'false')
        self.assertEqual(config['MP_SHIPPING_USPS_ENVIRONMENT'], 'tem')
        self.assertLessEqual(KEYS, config.keys())
        units = ROOT / 'config/systemd'
        timer = (units / 'dank-usps-label@.timer').read_text()
        service = (units / 'dank-usps-label@.service').read_text()
        for unit in (timer, service):
            self.assertNotIn('[Install]', unit)
            self.assertIn('ConditionPathExists=/run/rootedops/usps-%i-authorized', unit)
        self.assertIn('LoadCredential=shipping.env:/run/rootedops/mp-shipping.env', service)
        self.assertIn('--environment %i', service)
        self.assertIn('User=dankmushrooms', service)
        self.assertIn('ProtectHome=tmpfs', service)
        self.assertIn('BindReadOnlyPaths=/home/dankmushrooms/mushroomprocess/.shipping-venv', service)

    def test_projection_refuses_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / '.env'
            link = Path(directory) / 'linked.env'
            source.write_text(DOTENV)
            source.chmod(0o600)
            os.symlink(source, link)
            with self.assertRaises(OSError):
                project(link, Path(directory) / 'shipping.env')
