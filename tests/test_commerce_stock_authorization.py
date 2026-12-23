"""The stock publisher runs only with the exact policy, DSN projection and target that were activated."""
import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'integrations/commerce'), str(ROOT / 'scripts')]
import isolated_target as it  # noqa: E402


def load(name):
    spec = importlib.util.spec_from_file_location(name + '_authorization', ROOT / 'scripts' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


stock, deploy = load('commerce_stock_publish_local'), load('deploy_commerce_release_b')
REAL_RESOLVE = it.resolve
SYSTEM = '7721608081110310956'
CONFIG = dict(mode='review', woo_origin='https://shop.c5.test', mp_database='commerce_test', isolated_target='c5',
              not_before_gmt='2026-12-21T00:00:00', catalog_mode='dynamic_reviewed')
DECLARATION = dict(schema_version=1, target_id='c5', erp_origin='https://erp.c5.test', erp_site='erp.c5.test',
                   woo_origin='https://shop.c5.test', wordpress_container='c5-woo', mp_database='commerce_test',
                   database_host='10.205.0.10', database_system_identifier=SYSTEM)


def conninfo(dsn):
    return dict(part.split('=', 1) for part in dsn.split())


class StockAuthorizationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.etc, self.run_dir, self.targets = (self.base / n for n in ('etc', 'run', 'targets'))
        for path in (self.etc, self.run_dir, self.targets):
            path.mkdir()
        self.policy, self.projection = self.etc / 'commerce-stock.json', self.run_dir / 'commerce-stock.env'
        self.write(self.policy, json.dumps(CONFIG))
        self.write(self.projection, "COMMERCE_STOCK_MP_DSN='host=10.205.0.10 dbname=commerce_test password=private'\n")
        self.declare()
        self.server = dict(database='commerce_test', oid='16384', system=SYSTEM)
        self.states, self.shop = {}, {}
        self.login, self.excess = ('mp_stock_publisher', False, False, True, False), []
        self.connect = Mock(side_effect=self.connection)
        for target in (patch.object(it, 'resolve', lambda c: REAL_RESOLVE(c, root=self.targets, ownership=False)),
                       patch.dict(sys.modules, {'psycopg': SimpleNamespace(connect=self.connect),
                                                'psycopg.conninfo': SimpleNamespace(conninfo_to_dict=conninfo)})):
            target.start(); self.addCleanup(target.stop)

    def write(self, path, text):
        path.write_text(text); path.chmod(0o600)

    def declare(self, **changes):
        self.write(self.targets / 'c5.json', json.dumps(dict(DECLARATION, **changes)))

    def connection(self, dsn, **_):
        db = MagicMock()
        db.__enter__.return_value = db
        def execute(sql, params=None):
            cursor = MagicMock()
            cursor.fetchall.return_value = [(name,) for name in self.excess if (name.endswith(')')) == ('pg_proc' in sql) and 'pg_namespace' in sql
                                            and 'CREATE' not in sql]
            if 'pg_roles' in sql:
                cursor.fetchone.return_value = self.login
            elif 'system_identifier' in sql:
                cursor.fetchone.return_value = tuple(self.server[k] for k in ('database', 'oid', 'system'))
            else:
                cursor.fetchone.return_value = (self.login[0],)
            return cursor
        db.execute.side_effect = execute
        return db

    def docker(self, argv, **_):
        return SimpleNamespace(returncode=0, stderr='', stdout=json.dumps(dict(dict(
            home='https://shop.c5.test', enabled=True, manager=True, cutoff=1797811200, cutoff_type='integer', missing=[], products=[]), **self.shop)))

    def systemctl(self, argv, **_):
        return SimpleNamespace(returncode=0, stdout=self.states.get((argv[-1], argv[4]), 'inactive\n'), stderr='')

    def runtime(self, argv, **_):
        """Run the publisher's --authorize in process, as activation does with the installed runtime."""
        if argv[0] == 'systemctl':
            return self.systemctl(argv)
        self.assertNotIn('docker', argv)
        out = io.StringIO()
        try:
            with patch.object(sys, 'argv', argv[2:]), patch.object(stock, 'shop_check', lambda c, real=stock.shop_check: real(c, run=self.docker)), contextlib.redirect_stdout(out), \
                    patch.object(stock, 'refuse_legacy_publisher',
                                 lambda activation=False, real=stock.refuse_legacy_publisher: real(activation=activation, run=self.systemctl)):
                stock.main()
        except stock.NotAuthorized as exc:
            return SimpleNamespace(returncode=1, stdout='', stderr=f'Stock publication refused: {exc}\n')
        except Exception as exc:
            return SimpleNamespace(returncode=1, stdout='', stderr=f'Traceback\n{type(exc).__module__}.{type(exc).__name__}: {exc}\n'
                                   if type(exc) is not ValueError else f'ValueError: {exc}\n')
        return SimpleNamespace(returncode=0, stdout=out.getvalue(), stderr='')

    def test_only_one_component_publishes_stock(self):
        order = self.run_dir / 'commerce-order.json'
        self.write(order, json.dumps(dict(publication_enabled=True)))
        self.write(self.run_dir / 'commerce-order-worker-authorized', 'admission:x\n')
        with self.assertRaisesRegex(ValueError, 'order worker already publishes stock'):
            self.activate()
        self.assertFalse((self.run_dir / 'commerce-stock-authorized').exists())
        self.write(order, json.dumps(dict(publication_enabled=False, shipment_delivery_enabled=True)))
        self.activate()
        cfg = dict(automation_enabled=True, automatic_capture=False, publication_enabled=True,
                   channel_tax_policy=dict(enabled=True, policy_id='t', gift_only=True),
                   routine_order_policy=dict(enabled=True, policy_id='r', tax_policy_id='t', gift_only=True))
        self.write(order, json.dumps(cfg))
        with self.assertRaisesRegex(ValueError, 'shipment_delivery_enabled'):
            deploy.activate_component('gift-admission', self.run_dir, order, deploy.sha256_file(order))
        # Shipment delivery that could only fail later in the unattended worker is refused now.
        cfg.update(publication_enabled=False, shipment_delivery_enabled=True)
        settings = self.run_dir / 'commerce-order-worker.env'
        for change, env, reason in ((dict(), '', 'woo_origin'),
                                    (dict(woo_origin='https://shop.example.test'), 'WOO_MP_AUTHORIZATION="x"\n', 'COMMERCE_SHIPMENT_EVIDENCE_KEY')):
            cfg.update(change)
            self.write(settings, env)
            self.write(order, json.dumps(cfg))
            with self.assertRaisesRegex(ValueError, reason):
                deploy.activate_component('gift-admission', self.run_dir, order, deploy.sha256_file(order))
        self.write(settings, 'WOO_MP_AUTHORIZATION="x"\nCOMMERCE_SHIPMENT_EVIDENCE_KEY="y"\n')
        deploy.activate_component('gift-admission', self.run_dir, order, deploy.sha256_file(order))

    def test_notifications_and_scheduler_policies_are_checked_before_activation(self):
        policy = dict(enabled=True, version=1, policy_id='zero-balance-2026', treatments=['owner_distribution'],
                      reviewer='Synthetic', review_reference='synthetic', valid_from='2020-01-01T00:00:00Z',
                      valid_through='2020-06-01T00:00:00Z')
        config = self.run_dir / 'policy.json'
        self.write(self.run_dir / 'commerce-notifications.env', 'WOO_MP_AUTHORIZATION="x"\n')
        for component, value, reason in (
                ('notifications', dict(zero_balance_completion=policy), 'policy_not_current'),
                ('notifications', dict(zero_balance_completion=dict(policy, valid_from='2026-01-01T00:00:00Z',
                                                                    valid_through='2026-12-31T23:00:00Z')), 'DANK_MP_ZERO_BALANCE_KEY|policy_not_current'),
                ('woo-scheduler', dict(version=1, enabled=False), '')):
            self.write(config, json.dumps(value))
            with self.subTest(component), self.assertRaisesRegex(ValueError, reason):
                deploy.check_operating_requirements(component, value, self.run_dir)

    def activate(self, path=None, sha=None):
        path = path or self.policy
        return deploy.activate_component('stock', self.run_dir, path, sha or deploy.sha256_file(path),
                                         etc_dir=self.etc, run=self.runtime)

    def start(self):
        """What systemd does at each start: check the conditions, then copy the three credentials."""
        marker = self.run_dir / 'commerce-stock-authorized'
        if not marker.exists() or not self.projection.exists():
            return None
        credentials = self.base / 'credentials'
        shutil.rmtree(credentials, ignore_errors=True); credentials.mkdir()
        for source, name in ((marker, 'authorized'), (self.policy, 'commerce-stock.json'), (self.projection, 'commerce-stock.env')):
            shutil.copy(source, credentials / name)
        return stock.authorized_run(credentials)

    def test_the_activated_policy_projection_and_target_run(self):
        result = self.activate()
        self.assertEqual(result['target']['system_identifier'], SYSTEM)
        self.assertNotIn('private', json.dumps(result))
        config, worker = self.start()
        self.assertEqual(config, CONFIG)
        self.assertEqual(worker, {'COMMERCE_LIVE_MP_DSN': 'host=10.205.0.10 dbname=commerce_test password=private'})
        marker = self.run_dir / 'commerce-stock-authorized'
        self.assertEqual(marker.stat().st_mode & 0o777, 0o600)
        self.assertEqual([line.split(':')[0] for line in marker.read_text().splitlines()], ['stock', 'projection', 'target'])

    def test_activation_refuses_any_other_file_even_with_identical_bytes(self):
        other = self.base / 'commerce-stock.json'
        self.write(other, self.policy.read_text())
        link = self.etc / 'link.json'; link.symlink_to(self.policy)
        for path in (other, link):
            with self.assertRaisesRegex(ValueError, 'exact installed stock policy'):
                self.activate(path)
        with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
            self.activate(sha='0' * 64)
        self.projection.unlink()
        with self.assertRaisesRegex(ValueError, 'projection is not staged'):
            self.activate()
        self.assertFalse((self.run_dir / 'commerce-stock-authorized').exists())

    def test_policy_or_dsn_changed_after_activation_stops_before_connecting(self):
        self.activate()
        for path, text in ((self.policy, json.dumps(dict(CONFIG, site_key='other'))),
                           (self.policy, self.policy.read_text() + '\n'),
                           (self.projection, "COMMERCE_STOCK_MP_DSN='host=10.9.9.9 dbname=commerce_test password=private'\n")):
            original = path.read_text()
            self.write(path, text); self.connect.reset_mock()
            with self.assertRaisesRegex(stock.NotAuthorized, 'activate again') as raised:
                self.start()
            self.assertNotIn('10.9.9.9', str(raised.exception))
            self.connect.assert_not_called()
            self.write(path, original)
        self.start()

    def test_activation_and_preflight_need_matching_shop_settings(self):
        self.shop = dict(cutoff=1795402930)
        with self.assertRaisesRegex(ValueError, 'shop_cutoff_differs:policy=1797811200,shop=1795402930'):
            self.activate()
        self.assertFalse((self.run_dir / 'commerce-stock-authorized').exists())
        # The check itself runs while the previous publisher is still working.
        self.states = {('dank-woo-stock.timer', 'ActiveState'): 'active'}
        import commerce_component_deploy as scoped
        def runtime(argv):
            out = io.StringIO()
            with patch.object(sys, 'argv', argv[2:]), patch.object(stock, 'shop_check', lambda c, real=stock.shop_check: real(c, run=self.docker)), \
                    contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
                stock.main()
            return SimpleNamespace(stdout=out.getvalue())
        report = scoped.stock_preflight(self.policy, self.base, run=runtime)
        self.assertEqual((report['ok'], report['problems']), (False, ['shop_cutoff_differs:policy=1797811200,shop=1795402930']))
        self.shop = {}
        self.assertTrue(scoped.stock_preflight(self.policy, self.base, run=runtime)['ok'])
        self.assertEqual(scoped.stock_preflight(self.base / 'none', self.base)['problems'], [f"stock_policy_missing:{self.base / 'none'}"])

    def test_activation_needs_the_restricted_login(self):
        for login, excess, reason in (
                (('mp_worker', False, False, True, False), [], 'the login is mp_worker'),
                (('mp_stock_publisher', True, False, True, False), [], 'administrative role attributes'),
                (('mp_stock_publisher', False, True, True, False), [], 'belongs to another role'),
                (('mp_stock_publisher', False, False, False, False), [], 'cannot execute'),
                (('mp_stock_publisher', False, False, True, True), [], 'can create objects'),
                (self.login, ['mp_catalog_worker(jsonb)'], 'other privileged functions: mp_catalog_worker'),
                (self.login, ['public.mp_commerce_orders'], 'direct table or sequence access: public.mp_commerce_orders')):
            keep, self.login, self.excess = self.login, login, excess
            with self.subTest(reason), self.assertRaisesRegex(ValueError, reason):
                self.activate()
            self.login, self.excess = keep, []
        self.assertFalse((self.run_dir / 'commerce-stock-authorized').exists())
        self.activate()
        # Another login behind the same address is a different target.
        self.login = ('mp_worker', False, False, True, False)
        with self.assertRaisesRegex(stock.NotAuthorized, 'publication target'):
            self.start()

    def test_wrong_authorization_is_refused(self):
        self.activate()
        marker = self.run_dir / 'commerce-stock-authorized'
        good = marker.read_text()
        sha = deploy.sha256_file(self.policy)
        for text in ('', f'stock:{sha}\n', good.replace('stock:', 'admission:'), good.replace('target:', 'target:0'),
                     good.splitlines()[0] + '\n' + good.splitlines()[1] + '\n', good + 'extra:1\n'):
            self.write(marker, text)
            with self.assertRaises(stock.NotAuthorized, msg=text[:20]):
                self.start()

    def test_reboot_skips_the_run_and_recovery_needs_a_new_activation(self):
        self.activate()
        marker = (self.run_dir / 'commerce-stock-authorized').read_text()
        projection = self.projection.read_text()
        for name in list(self.run_dir.iterdir()):
            name.unlink()  # /run is tmpfs
        self.assertIsNone(self.start())
        # A copied marker does not authorize a database restored on another server or recreated on this one.
        self.write(self.run_dir / 'commerce-stock-authorized', marker)
        self.write(self.projection, projection)
        self.server['oid'] = '99999'
        with self.assertRaisesRegex(stock.NotAuthorized, 'publication target'):
            self.start()
        self.activate()
        self.start()

    def test_isolated_target_is_proven_by_host_and_server_not_by_name(self):
        self.server['system'] = '7000000000000000001'
        with self.assertRaisesRegex(ValueError, 'not the declared isolated server'):
            self.activate()
        self.server['system'] = SYSTEM
        self.write(self.projection, "COMMERCE_STOCK_MP_DSN='host=10.1.1.1 dbname=commerce_test password=private'\n")
        with self.assertRaisesRegex(ValueError, 'host differs') as raised:
            self.activate()
        self.assertNotIn('private', str(raised.exception))
        self.declare(database_host='', database_system_identifier='')
        with self.assertRaisesRegex(ValueError, 'declares no database_host'):
            self.activate()

    def test_a_changed_declaration_needs_a_new_activation(self):
        self.activate()
        self.declare(wordpress_container='another-woo')
        with self.assertRaisesRegex(stock.NotAuthorized, 'publication target'):
            self.start()

    def test_previous_publisher_blocks_activation_and_every_run(self):
        for unit, prop, value in (('dank-woo-stock.timer', 'ActiveState', 'active'),
                                  ('dank-woo-stock.service', 'ActiveState', 'activating'),
                                  ('dank-woo-stock.timer', 'UnitFileState', 'enabled')):
            self.states = {(unit, prop): value}
            with self.assertRaisesRegex(ValueError, 'previous stock publisher'):
                self.activate()
        self.assertFalse((self.run_dir / 'commerce-stock-authorized').exists())
        self.states = {('dank-woo-stock.timer', 'ActiveState'): 'active'}
        with self.assertRaises(stock.NotAuthorized):
            stock.refuse_legacy_publisher(run=self.systemctl)
        with self.assertRaisesRegex(stock.NotAuthorized, 'Cannot verify'):
            stock.refuse_legacy_publisher(run=lambda *a, **k: SimpleNamespace(returncode=1, stdout='', stderr=''))
        self.states = {}
        stock.refuse_legacy_publisher(run=self.systemctl)

    def main(self, *argv):
        with patch.object(sys, 'argv', ['publisher', *map(str, argv)]):
            stock.main()

    def test_previous_publisher_refuses_while_the_component_is_authorized(self):
        marker = self.base / 'marker'; marker.write_text('x')
        worker = self.base / 'worker.json'; self.write(worker, '{"COMMERCE_LIVE_MP_DSN": "x"}')
        argv = ('--config', self.policy, '--worker-env', worker, '--state-dir', self.base / 'state')
        with patch.object(stock, 'AUTHORIZATION', marker), patch.object(stock, 'publish', return_value={}) as publish:
            with self.assertRaisesRegex(stock.NotAuthorized, 'is authorized on this host'):
                self.main(*argv)
            publish.assert_not_called()
            marker.unlink()
            with contextlib.redirect_stdout(io.StringIO()):
                self.main(*argv)
            publish.assert_called_once()

    def test_component_run_refuses_an_unauthorized_direct_configuration(self):
        for argv in (('--config', self.policy, '--state-dir', self.base),
                     ('--credentials-dir', self.base, '--config', self.policy, '--state-dir', self.base)):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.main(*argv)

    def test_every_publication_connection_is_verified(self):
        self.server['system'] = '7000000000000000001'
        docker = Mock()
        with self.assertRaisesRegex(it.IsolatedTargetError, 'not the declared isolated server'):
            stock.publish(CONFIG, {'COMMERCE_LIVE_MP_DSN': 'host=10.205.0.10 dbname=commerce_test'}, self.base, run=docker)
        docker.assert_not_called()

    def test_rollback_of_all_components_stops_the_stock_publisher(self):
        self.activate()
        result = deploy.rollback_component('all', self.run_dir)
        self.assertIn('sudo systemctl stop rootedops-stock-publisher.timer', result['systemd_stop_commands'])
        self.assertFalse((self.run_dir / 'commerce-stock-authorized').exists())


if __name__ == '__main__':
    unittest.main()
