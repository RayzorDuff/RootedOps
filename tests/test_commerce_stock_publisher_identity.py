"""The dedicated stock publisher login: narrow interface, provisioning, reuse, rotation and secrecy."""
import base64
import contextlib
import hashlib
import hmac
import io
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'integrations/commerce'), str(ROOT / 'scripts')]
import catalog_mapping as cm  # noqa: E402
import isolated_target as it  # noqa: E402
import mp_publication as pub  # noqa: E402
import provision_stock_publisher as tool  # noqa: E402


class InterfaceTests(unittest.TestCase):
    """With stock_interface the publisher sends nothing but calls of the one function."""
    def setUp(self):
        self.calls, self.answers = [], {}
        db = MagicMock(); db.__enter__.return_value = db
        def execute(sql, params):
            self.assertEqual(sql, 'SELECT public.mp_stock_publisher(%s::jsonb)')
            payload = json.loads(params[0]); self.calls.append(payload)
            cursor = MagicMock(); cursor.fetchone.return_value = (self.answers[payload['action']],)
            return cursor
        db.execute.side_effect = execute
        self.mp = SimpleNamespace(connect=lambda: db, stock_interface=True)
        self.mapping = dict(ecommerce_id=62, woo_id=11, sku='S', source_key='k', revision=3)
        self.row = dict(ecommerce_id=62, available=4, provider='woocommerce', site_key='danks.store', external_product_id='9',
                        external_variation_id='11', external_sku='S', pool_key='p', is_owner=True, represented=[['45', '2', 1]])

    def test_one_publication_cycle(self):
        cohort = dict(cohort_revision='r', active_mappings=[], paused_mappings=[], disable_pending_mappings=[], order_mappings=[])
        self.answers = dict(active_cohort=cohort, inventory=dict(revision=7, products=[self.row]), confirm_stock={}, record_visibility=dict(updated=1))
        cm.load_reviewed_cohort(self.mp, dict(catalog_mode='dynamic_reviewed', min_active_mappings=0))
        snapshot = pub.inventory_snapshot(self.mp, [self.mapping], 'danks.store')
        self.assertEqual(snapshot, dict(revision=7, products=[dict(woo_id=11, parent_woo_id=9, sku='S', source_key='k',
                                                                   available=4, represented={'45:2': 1})]))
        receipt = dict(publication=dict(status='published', revision=7),
                       products=[dict(woo_id=11, sku='S', quantity=3, woo_status='publish')])
        cm.confirm_stock(self.mp, 'danks.store', snapshot, [self.mapping], [], receipt, 'x')
        self.assertEqual([c['action'] for c in self.calls], ['active_cohort', 'inventory', 'confirm_stock'])
        self.assertEqual({(c['provider'], c['site_key']) for c in self.calls}, {('woocommerce', 'danks.store')})

    def test_target_and_pool_checks_are_the_same_as_before(self):
        for change, reason in ((dict(site_key='other'), 'Exact MP'), (dict(is_owner=False), 'pool owner'),
                               (dict(external_sku='T'), 'identity differs'), (dict(external_variation_id='12'), 'identity differs')):
            self.answers = dict(inventory=dict(revision=7, products=[dict(self.row, **change)]))
            with self.subTest(change), self.assertRaisesRegex(ValueError, reason):
                pub.inventory_snapshot(self.mp, [self.mapping], 'danks.store')
        self.answers = dict(inventory=dict(revision=7, products=[]))
        with self.assertRaisesRegex(ValueError, 'Exact MP'):
            pub.inventory_snapshot(self.mp, [self.mapping], 'danks.store')
        second = dict(self.mapping, ecommerce_id=63, woo_id=12)
        self.answers = dict(inventory=dict(revision=7, products=[self.row, dict(self.row, ecommerce_id=63, external_variation_id='12')]))
        with self.assertRaisesRegex(ValueError, 'share physical inventory'):
            pub.inventory_snapshot(self.mp, [self.mapping, second], 'danks.store')


class PostgresError(Exception):
    pass


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.env = self.base / '.env'
        self.write("COMMERCE_LIVE_MP_DSN='host=10.0.0.5 port=5433 dbname=mushroomprocess_bridge user=worker password=other'\nKEEP=1\n")
        ops = self.base / 'mp/schema/pgsql/operations'; ops.mkdir(parents=True)
        (ops / '104_stock_publisher_provision.sql').write_text('PROVISION;\n\\ir 104_stock_publisher_verify.inc\n')
        (ops / '104_stock_publisher_verify.inc').write_text('VERIFY;\n')
        self.server = dict(database='mushroomprocess_bridge', system_identifier='77', interface=True, role=False)
        self.verifier, self.sql, self.excess, self.reached = None, [], [], '77'
        parse = lambda dsn: dict(part.split('=', 1) for part in dsn.split())
        module = SimpleNamespace(connect=self.connect, Error=PostgresError)
        info = SimpleNamespace(conninfo_to_dict=parse, make_conninfo=lambda **k: ' '.join(f'{a}={b}' for a, b in k.items()))
        p = patch.dict(sys.modules, {'psycopg': module, 'psycopg.conninfo': info}); p.start(); self.addCleanup(p.stop)
        p = patch.object(tool, 'problems', lambda db: list(self.excess)); p.start(); self.addCleanup(p.stop)
        self.args = SimpleNamespace(dotenv=self.env, mp_repo=self.base / 'mp', container='pg', owner=None, host=None, port=None,
                                    docker=['docker'], marker=self.base / 'authorized', destination=it.PRODUCTION,
                                    mp_database='mushroomprocess_bridge')

    def write(self, text):
        self.env.write_text(text); self.env.chmod(0o600)

    def run_psql(self, argv, *, input, **_):
        self.sql.append(input); self.assertNotIn('PASSWORD', ' '.join(argv))
        if input.startswith('SELECT json_build_object'):
            return SimpleNamespace(returncode=0, stdout=json.dumps(self.server), stderr='')
        if input.startswith('PROVISION'):
            self.assertEqual(input, 'PROVISION;\nVERIFY;\n\n')
            if self.excess:
                return SimpleNamespace(returncode=3, stdout='', stderr='psql: ERROR:  mp_stock_publisher has direct access to: x\n')
            self.server['role'] = True
        else:
            self.verifier = re.fullmatch(r"ALTER ROLE mp_stock_publisher PASSWORD '(SCRAM[^']+)';", input)[1]
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    def connect(self, dsn, **_):
        found = dict(part.split('=', 1) for part in dsn.split())
        if found['user'] == 'mp_stock_publisher':
            _, rounds_salt, keys = (self.verifier or 'x$1:AA==$x:x').split('$')
            rounds, salt = rounds_salt.split(':')
            salted = hashlib.pbkdf2_hmac('sha256', found['password'].encode(), base64.b64decode(salt), int(rounds))
            key = base64.b64encode(hashlib.sha256(hmac.digest(salted, b'Client Key', 'sha256')).digest()).decode()
            if key != keys.split(':')[0]:
                raise PostgresError('password authentication failed for ' + dsn)
        db = MagicMock(); db.__enter__.return_value = db
        db.execute.return_value.fetchone.return_value = ('mushroomprocess_bridge', '1', self.reached)
        return db

    def provision(self, **options):
        return tool.provision(self.args, run=self.run_psql, connect=self.connect, **options)

    def password(self):
        return re.search(r'password=([^"\s]+)"', self.env.read_text())[1]

    def test_first_run_stores_a_working_credential_and_shows_nothing(self):
        report = self.provision()
        self.assertTrue(report['ready']); self.assertEqual(report['changed'], ['COMMERCE_STOCK_MP_DSN'])
        text, password = self.env.read_text(), self.password()
        self.assertIn('COMMERCE_STOCK_MP_DSN="host=10.0.0.5 port=5433 dbname=mushroomprocess_bridge user=mp_stock_publisher password=', text)
        self.assertIn('KEEP=1', text); self.assertEqual(self.env.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(password, json.dumps(report)); self.assertFalse(any(password in sql for sql in self.sql))

    def test_repeat_and_restore_keep_the_credential(self):
        self.provision(); before = self.env.read_bytes(); self.sql.clear()
        report = self.provision()
        self.assertEqual((report['changed'], report['credential_kept'], report['ready']), ([], True, True))
        self.assertEqual(self.env.read_bytes(), before); self.assertFalse(any('ALTER ROLE' in sql for sql in self.sql))
        # The database was rebuilt without the role's password: the stored credential no longer works.
        self.verifier = None
        self.assertEqual(self.provision()['changed'], ['COMMERCE_STOCK_MP_DSN'])
        self.assertNotEqual(self.env.read_bytes(), before)

    def test_rotation_and_replacing_another_login(self):
        self.write(self.env.read_text() + 'COMMERCE_STOCK_MP_DSN="host=10.0.0.5 dbname=mushroomprocess_bridge user=worker password=other"\n')
        self.assertEqual(self.provision()['replaced_login'], 'worker')
        old = self.password()
        self.assertTrue(self.provision(rotate=True)['ready']); self.assertNotEqual(self.password(), old)
        self.assertEqual(self.env.read_text().count('COMMERCE_STOCK_MP_DSN='), 1)
        self.args.marker.write_text('x'); before = self.env.read_bytes()
        with self.assertRaisesRegex(tool.Refused, 'authorized with the current credential'):
            self.provision(rotate=True)
        self.assertEqual(self.env.read_bytes(), before)
        self.assertTrue(self.provision()['ready'])  # checking and keeping it needs no stop

    def test_refusals_leave_the_env_unchanged(self):
        before = self.env.read_bytes()
        def excess(): self.excess = ['x']
        def elsewhere(): self.excess = []; self.reached = '88'
        def missing(): self.reached = '77'; self.server['interface'] = False
        for change, reason in ((excess, 'direct access'), (elsewhere, 'different PostgreSQL server'), (missing, 'migration 104')):
            change()
            with self.subTest(reason), self.assertRaisesRegex(tool.Refused, reason):
                self.provision()
            self.assertEqual(self.env.read_bytes(), before)
        self.write('KEEP=1\n'); self.server['interface'] = True
        with self.assertRaisesRegex(tool.Refused, '--host'):
            self.provision()

    def test_a_connection_error_never_repeats_the_dsn(self):
        self.write(self.env.read_text() + 'COMMERCE_STOCK_MP_DSN="host=10.0.0.5 dbname=mushroomprocess_bridge user=mp_stock_publisher password=stale"\n')
        server, _, _, _, state = tool.inspect(self.args, run=self.run_psql, connect=self.connect)
        self.assertEqual(state['problems'], ['it cannot connect (PostgresError)'])
        self.assertNotIn('stale', json.dumps(tool.summary(self.args, server, state)))

    def test_rotate_needs_the_login_name(self):
        with patch.object(sys, 'argv', ['x', 'rotate', '--dotenv', str(self.env)]), contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(SystemExit):
            tool.main()


if __name__ == '__main__':
    unittest.main()
