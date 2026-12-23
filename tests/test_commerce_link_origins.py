"""Restored production catalog link origins are fenced and reconciled before operator access."""
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import commerce_link_origins as lo  # noqa: E402

DECLARATION = {'schema_version': 1, 'target_id': 'c5', 'description': 'synthetic acceptance stack',
               'erp_origin': 'https://erp.c5.test', 'erp_site': 'erp-test.danks.store',
               'woo_origin': 'https://shop.c5.test', 'wordpress_container': 'c5-woo',
               'inbox_database': 'commerce_inbox_c5', 'mp_database': 'commerce_test',
               'ca_file': '/etc/rootedops/isolated-commerce-targets/c5-ca.crt'}
PRODUCTION_ROW = {'provider': 'woocommerce', 'site_key': 'danks.store', 'public_origin': 'https://dankmushrooms.net',
                  'admin_origin': 'https://dankmushrooms.net/wp-admin', 'erp_origin': 'https://erp.danks.store'}


class FakeDatabase:
    """Applies the tool's reconcile UPDATE to one in-memory channel row."""

    def __init__(self, row):
        self.row = dict(row)
        self.statements = []

    def __call__(self, cmd, capture_output, text, check):
        sql = cmd[-1]
        self.statements.append((cmd[:4], sql))
        if sql.startswith('UPDATE'):
            for column, value in re.findall(r"(\w+_origin)='([^']*)'", sql.split(' WHERE ')[0]):
                self.row[column] = value
            return type('R', (), {'stdout': ''})()
        return type('R', (), {'stdout': json.dumps([self.row])})()


class LinkOriginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'c5.json').write_text(json.dumps(DECLARATION))

    def main(self, *argv, db):
        out = io.StringIO()
        with redirect_stdout(out):
            code = lo.main(list(argv), run=db, root=self.root, ownership=False)
        return code, json.loads(out.getvalue())

    def args(self, command, *extra):
        return (command, '--docker-container', 'c5-mp-pg', '--user', 'mp_owner', '--database', 'commerce_test', *extra)

    def test_check_flags_restored_production_links(self):
        code, report = self.main(*self.args('check'), db=FakeDatabase(PRODUCTION_ROW))
        self.assertEqual(code, 1)
        self.assertEqual(report['production_links'], 1)
        self.assertEqual(report['rows'][0]['state'], 'production')

    def test_fence_matches_every_production_host_and_only_those(self):
        regex = re.compile(lo._ORIGIN_REGEX, re.I)
        for origin in ('https://dankmushrooms.net', 'https://dankmushrooms.net/wp-admin', 'https://erp.danks.store',
                       'https://shop.rootedpsyche.org', 'https://DANKS.STORE'):
            self.assertTrue(regex.match(origin), origin)
        for origin in ('https://shop.c5.test', 'https://notdanks.store', 'https://danks.store.evil.test',
                       'https://restored-link-origin.invalid'):
            self.assertFalse(regex.match(origin), origin)
        self.assertIn('mp_catalog_channel_config', lo.LINK_ORIGIN_FENCE)
        fenced = {c: lo.FENCED_HOST for c in lo.ORIGIN_COLUMNS}
        self.assertEqual(lo.classify({c: 'https://' + h for c, h in fenced.items()}), 'fenced')

    def test_reconcile_points_links_at_the_declared_isolated_hosts(self):
        db = FakeDatabase(PRODUCTION_ROW)
        code, result = self.main(*self.args('reconcile', '--isolated-target', 'c5'), db=db)
        self.assertEqual(code, 0)
        self.assertTrue(result['changed'])
        self.assertEqual(result['before']['rows'][0]['state'], 'production')
        self.assertEqual(result['after']['rows'][0]['state'], 'isolated')
        self.assertEqual(db.row['public_origin'], 'https://shop.c5.test')
        self.assertEqual(db.row['admin_origin'], 'https://shop.c5.test/wp-admin')
        self.assertEqual(db.row['erp_origin'], 'https://erp.c5.test')
        # Idempotent: a second run changes nothing.
        code, again = self.main(*self.args('reconcile', '--isolated-target', 'c5'), db=db)
        self.assertEqual((code, again['changed']), (0, False))

    def test_reconcile_requires_a_matching_reviewed_declaration(self):
        with self.assertRaises(SystemExit):
            self.main(*self.args('reconcile'), db=FakeDatabase(PRODUCTION_ROW))
        with self.assertRaises(SystemExit):
            self.main(*self.args('reconcile', '--isolated-target', 'missing'), db=FakeDatabase(PRODUCTION_ROW))
        args = ('reconcile', '--docker-container', 'x', '--user', 'u', '--database', 'mushroomprocess_bridge',
                '--isolated-target', 'c5')
        db = FakeDatabase(PRODUCTION_ROW)
        with self.assertRaises(SystemExit):
            self.main(*args, db=db)
        self.assertEqual(db.statements, [])

    def test_reconcile_sql_refuses_non_isolated_hosts(self):
        target = lo.destination_from_declaration(DECLARATION)
        self.assertIn("'https://shop.c5.test'", lo.reconcile_sql(target))
        bad = type('D', (), {'woo_origin': 'https://dankmushrooms.net', 'erp_origin': 'https://erp.c5.test'})()
        with self.assertRaises(lo.IsolatedTargetError):
            lo.reconcile_sql(bad)


if __name__ == '__main__':
    unittest.main()
