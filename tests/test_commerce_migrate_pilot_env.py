import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import commerce_migrate_pilot_env as migration


class PilotEnvMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dotenv = self.private('source.env', 'COMMERCE_INBOX_DSN=legacy\n')
        self.receiver = self.private('receiver.json', json.dumps({
            'COMMERCE_LIVE_INBOX_DSN': 'synthetic-live',
            'COMMERCE_LIVE_WEBHOOK_SECRET': 'synthetic-secret',
            'COMMERCE_PRODUCTION_ORDER_PILOT': '1',
        }))
        self.worker = self.private('worker.json', json.dumps({
            'COMMERCE_LIVE_INBOX_DSN': 'synthetic-live',
            'COMMERCE_LIVE_MP_DSN': 'synthetic-worker',
            'CLOVER_LIVE_PRIVATE_KEY': 'synthetic-key',
            'UNRELATED_SECRET': 'never-import',
        }))

    def private(self, name, content):
        path = self.root / name
        path.write_text(content)
        path.chmod(0o600)
        return path

    def test_stage_preserves_names_and_original(self):
        output = self.root / 'staged.env'
        report = migration.stage(self.dotenv, self.receiver, self.worker, output)
        self.assertEqual(report['conflicts'], [])
        self.assertEqual(self.dotenv.read_text(), 'COMMERCE_INBOX_DSN=legacy\n')
        self.assertIn('COMMERCE_INBOX_DSN=legacy', output.read_text())
        self.assertIn('COMMERCE_LIVE_MP_DSN=synthetic-worker', output.read_text())
        self.assertNotIn('UNRELATED_SECRET', output.read_text())
        self.assertNotIn('synthetic-secret', json.dumps(report))
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            migration.stage(self.dotenv, self.receiver, self.worker, output)

    def test_conflict_blocks_writes(self):
        self.dotenv.write_text('COMMERCE_LIVE_INBOX_DSN=other\n')
        output = self.root / 'staged.env'
        report = migration.plan(self.dotenv, self.receiver, self.worker)[0]
        self.assertIn('COMMERCE_LIVE_INBOX_DSN', report['conflicts'])
        with self.assertRaises(ValueError):
            migration.stage(self.dotenv, self.receiver, self.worker, output)
        self.assertFalse(output.exists())

    def test_public_and_symlink_sources_refused(self):
        self.receiver.chmod(0o644)
        with self.assertRaises(ValueError):
            migration.plan(self.dotenv, self.receiver, self.worker)
        link = self.root / 'link'
        link.symlink_to(self.worker)
        with self.assertRaises(OSError):
            migration.plan(self.dotenv, link, self.worker)


if __name__ == '__main__':
    unittest.main()
