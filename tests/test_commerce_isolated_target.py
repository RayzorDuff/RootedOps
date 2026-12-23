"""Isolated acceptance destinations never weaken the production pins of the commerce workers."""
import base64
import importlib.util
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
import isolated_target as it  # noqa: E402
REAL_RESOLVE = it.resolve
from inbox import PostgresInventory, ReviewedERP  # noqa: E402
from staging_origin import order_pair  # noqa: E402

spec = importlib.util.spec_from_file_location('local_stock_isolated', ROOT / 'scripts/commerce_stock_publish_local.py')
local_stock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(local_stock)

DECLARATION = {'schema_version': 1, 'target_id': 'c5', 'description': 'synthetic acceptance stack',
               'erp_origin': 'https://erp.c5.test', 'erp_site': 'erp-test.danks.store',
               'woo_origin': 'https://shop.c5.test', 'wordpress_container': 'c5-woo',
               'inbox_database': 'commerce_inbox_c5', 'mp_database': 'commerce_test',
               'ca_file': '/etc/rootedops/isolated-commerce-targets/c5-ca.crt',
               'database_host': '10.205.0.10', 'database_system_identifier': '7721608081110310956'}


class Targets:
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def declare(self, **changes):
        data = dict(DECLARATION, **changes)
        (self.root / (data['target_id'] + '.json')).write_text(json.dumps(data))
        return data

    def resolve(self, config):
        return it.resolve(config, root=self.root, ownership=False)


class ResolveTests(Targets, unittest.TestCase):
    def test_configuration_without_target_keeps_the_production_pin(self):
        self.assertIs(self.resolve({'mp_database': 'anything'}), it.PRODUCTION)
        self.assertFalse(it.PRODUCTION.isolated)

    def test_declared_target_resolves_only_with_matching_configuration(self):
        self.declare()
        dest = self.resolve({'isolated_target': 'c5', 'mp_database': 'commerce_test',
                             'inbox_database': 'commerce_inbox_c5', 'woo_origin': 'https://shop.c5.test'})
        self.assertTrue(dest.isolated)
        self.assertEqual((dest.erp_origin, dest.erp_site, dest.wordpress_container),
                         ('https://erp.c5.test', 'erp-test.danks.store', 'c5-woo'))
        for key, value in (('mp_database', 'other'), ('inbox_database', 'other'),
                           ('woo_origin', 'https://shop2.c5.test')):
            with self.assertRaises(it.IsolatedTargetError, msg=key):
                self.resolve({'isolated_target': 'c5', key: value})

    def test_a_configuration_alone_cannot_redirect_a_worker(self):
        with self.assertRaisesRegex(it.IsolatedTargetError, 'No isolated target declaration'):
            self.resolve({'isolated_target': 'c5'})
        self.declare(target_id='other')
        (self.root / 'c5.json').write_text(json.dumps(dict(DECLARATION, target_id='other')))
        with self.assertRaisesRegex(it.IsolatedTargetError, 'id differs'):
            self.resolve({'isolated_target': 'c5'})

    def test_production_or_public_destinations_are_refused(self):
        bad = [('erp_origin', 'https://erp.danks.store'), ('erp_origin', 'https://erp.example.com'),
               ('woo_origin', 'https://dankmushrooms.net'), ('woo_origin', 'http://shop.c5.test'),
               ('woo_origin', 'https://shop.c5.test:8443'), ('woo_origin', 'https://danks.store.test.danks.store'),
               ('erp_site', 'erp.danks.store'), ('mp_database', 'mushroomprocess_bridge'),
               ('inbox_database', 'commerce_test'), ('wordpress_container', 'dank-store-test-dank-wordpress-1'),
               ('ca_file', '/home/user/ca.crt'), ('unexpected', 1)]
        for key, value in bad:
            self.declare(**{key: value})
            with self.assertRaises(it.IsolatedTargetError, msg=f'{key}={value}'):
                self.resolve({'isolated_target': 'c5'})

    def test_declaration_must_be_root_owned(self):
        self.declare()
        if os.geteuid() != 0:
            with self.assertRaisesRegex(it.IsolatedTargetError, 'root-owned'):
                it.resolve({'isolated_target': 'c5'}, root=self.root)

    def test_invalid_target_ids_are_refused(self):
        for value in ('../etc', 'C5', '', 5, 'a'):
            with self.assertRaises(it.IsolatedTargetError):
                self.resolve({'isolated_target': value})


class AdapterTests(Targets, unittest.TestCase):
    def test_adapters_accept_only_the_destination_they_were_given(self):
        self.declare()
        dest = self.resolve({'isolated_target': 'c5'})
        erp = ReviewedERP('https://erp.c5.test', 'token a:b', {}, None, production=True, destination=dest)
        self.assertIs(erp.destination, dest)
        self.assertEqual(PostgresInventory(None, 'erp-test.danks.store', production=True, destination=dest).erp_site,
                         'erp-test.danks.store')
        with self.assertRaises(ValueError):
            ReviewedERP('https://erp.danks.store', 'token a:b', {}, None, production=True, destination=dest)
        with self.assertRaises(ValueError):
            PostgresInventory(None, 'erp.danks.store', production=True, destination=dest)
        # The production pin is unchanged with or without the production destination.
        self.assertEqual(ReviewedERP('https://erp.danks.store', 'token a:b', {}, None, production=True,
                                     destination=it.PRODUCTION).base, 'https://erp.danks.store')
        with self.assertRaises(ValueError):
            ReviewedERP('https://erp.c5.test', 'token a:b', {}, None, production=True)
        with self.assertRaises(ValueError):
            ReviewedERP('https://erp.c5.test', 'token a:b', {}, None, production=True, destination=it.PRODUCTION)

    def test_order_pair_accepts_an_isolated_erp_only_through_its_destination(self):
        self.declare()
        dest = self.resolve({'isolated_target': 'c5'})
        self.assertEqual(order_pair('https://erp.c5.test', 'https://danks.store', production=True, destination=dest),
                         ('https://erp.c5.test', 'https://danks.store'))
        for erp, shop, d in (('https://erp.c5.test', 'https://danks.store', None),
                             ('https://erp.c5.test', 'https://danks.store', it.PRODUCTION),
                             ('https://erp.other.test', 'https://danks.store', dest),
                             ('https://erp.c5.test', 'https://other.store', dest)):
            with self.assertRaises(ValueError):
                order_pair(erp, shop, production=True, destination=d)

    def test_erp_transport_uses_the_private_ca_only_for_test_origins(self):
        import customer_signals
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            return SimpleNamespace(returncode=0, stdout='{"message": {}}\n200', stderr='')

        with patch.dict(os.environ, {'COMMERCE_ISOLATED_CA_FILE': '/etc/rootedops/ca.crt'}), \
                patch.object(customer_signals.subprocess, 'run', run):
            customer_signals.request_erp_customer('https://erp.c5.test/api/method/rootedops_commerce.order_service.resolve_order',
                                                  'token a:b', 'POST', {'payload': '{}'})
            customer_signals.request_erp_customer('https://erp.danks.store/api/method/rootedops_commerce.order_service.resolve_order',
                                                  'token a:b', 'POST', {'payload': '{}'})
        self.assertIn('--cacert', calls[0])
        self.assertNotIn('--cacert', calls[1])


class StockPublisherTests(Targets, unittest.TestCase):
    def config(self, **changes):
        return dict(dict(mode='review', woo_origin='https://shop.c5.test', mp_database='commerce_test',
                         isolated_target='c5', not_before_gmt='2026-12-21T00:00:00', catalog_mode='dynamic_reviewed'),
                    **changes)

    def test_isolated_publication_targets_the_declared_container_and_home(self):
        self.declare()
        receipt = dict(publication=dict(status='published', count=0, revision=3), products=[])
        docker = Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps(receipt), stderr=''))
        db = MagicMock()
        db.__enter__.return_value.execute.return_value.fetchone.return_value = [3]
        db.execute.return_value.fetchone.return_value = ('commerce_test', '16384', '7721608081110310956')
        resolve = lambda config: REAL_RESOLVE(config, root=self.root, ownership=False)  # noqa: E731
        cohort = dict(catalog_mode='dynamic_reviewed', cohort_revision='r', active_mappings=[],
                      paused_mappings=[], disable_pending_mappings=[], order_mappings=[])
        with TemporaryDirectory() as directory, patch.object(it, 'resolve', resolve), \
                patch.dict(sys.modules, {'psycopg': SimpleNamespace(connect=Mock(return_value=db)),
                                         'psycopg.conninfo': SimpleNamespace(
                                             conninfo_to_dict=lambda _: {'dbname': 'commerce_test', 'host': '10.205.0.10'})}), \
                patch('catalog_mapping.publication_guard', MagicMock()), \
                patch('catalog_mapping.load_reviewed_cohort', return_value=cohort), \
                patch('catalog_mapping.confirm_stock'), patch('catalog_mapping.record_stock_visibility'):
            local_stock.publish(self.config(), {'COMMERCE_LIVE_MP_DSN': 'private'}, Path(directory), run=docker)
        argv = docker.call_args.args[0]
        self.assertEqual(argv[:6], ['docker', 'exec', '-i', '-w', '/var/www/html', 'c5-woo'])
        sent = docker.call_args.kwargs['input']
        payload = json.loads(base64.b64decode(sent.split("base64_decode('")[1].split("'")[0]))
        self.assertEqual(payload['home'], 'https://shop.c5.test')
        self.assertIn("!== $input['home']", sent)

    def test_isolated_configuration_without_declaration_or_with_production_names_fails(self):
        with self.assertRaises(ValueError):
            local_stock.reviewed_config(self.config())  # no declaration on this host
        self.declare()
        dest = it.resolve(self.config(), root=self.root, ownership=False)
        with self.assertRaises(ValueError):
            local_stock.reviewed_config(self.config(woo_origin='https://dankmushrooms.net'), dest)
        self.declare(wordpress_container='')
        with patch.object(it, 'resolve', lambda c: REAL_RESOLVE(c, root=self.root, ownership=False)):
            with self.assertRaisesRegex(ValueError, 'WordPress container'):
                local_stock.destination(self.config())

    def test_production_configuration_is_unchanged(self):
        dest = local_stock.destination(dict(mode='review', woo_origin='https://dankmushrooms.net',
                                            mp_database='mushroomprocess_bridge'))
        self.assertIs(dest, it.PRODUCTION)
        self.assertEqual(dest.wordpress_container, 'dank-store-test-dank-wordpress-1')


class NotificationWorkerTests(Targets, unittest.TestCase):
    """shipment_notifications keeps its production allow-list unless a declared isolated target is resolved."""

    def setUp(self):
        super().setUp()
        import shipment_notifications
        self.sn = shipment_notifications
        self.declare()
        self.dest = self.resolve({'isolated_target': 'c5', 'woo_origin': 'https://shop.c5.test'})

    def run_curl(self, origin, destination):
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            return SimpleNamespace(returncode=0, stdout='{"order_lines": []}\n200', stderr='')

        with patch.object(self.sn.subprocess, 'run', run):
            self.sn._woo_rootedops_request(origin, 'Basic c3ludGhldGlj', 'GET', '/orders/43/fulfillment-events',
                                           destination=destination)
        return calls[0]

    def test_production_allow_list_is_unchanged(self):
        for destination in (None, it.PRODUCTION):
            self.assertEqual(self.sn._validate_woo_origin('https://dankmushrooms.net', destination=destination),
                             'https://dankmushrooms.net')
            with self.assertRaisesRegex(ValueError, 'reviewed WooCommerce origin'):
                self.sn._validate_woo_origin('https://shop.c5.test', destination=destination)
        argv = self.run_curl('https://dankmushrooms.net', it.PRODUCTION)
        self.assertNotIn('--cacert', argv)

    def test_isolated_destination_accepts_only_its_declared_shop(self):
        self.assertEqual(self.sn._validate_woo_origin('https://shop.c5.test/', destination=self.dest),
                         'https://shop.c5.test')
        for origin in ('https://dankmushrooms.net', 'https://danks.store', 'https://other.c5.test',
                       'http://127.0.0.1:8080', ''):
            with self.assertRaisesRegex(ValueError, 'declared isolated WooCommerce origin'):
                self.sn._validate_woo_origin(origin, allow_http_loopback=True, destination=self.dest)
        with self.assertRaises(ValueError):
            self.sn.woo_event_transport('https://dankmushrooms.net', 'Basic c3ludGhldGlj', destination=self.dest)
        argv = self.run_curl('https://shop.c5.test', self.dest)
        self.assertEqual(argv[argv.index('--cacert') + 1], DECLARATION['ca_file'])
        self.assertEqual(argv[-1], 'https://shop.c5.test/wp-json/rootedops/v1/orders/43/fulfillment-events')

    def main(self, config, command='verify-config'):
        import private_config
        out = []
        with patch.object(sys, 'argv', ['shipment_notifications.py', command, '--config', '/c/commerce-notifications.json']), \
                patch.object(private_config, 'read_private_json', lambda *a, **k: dict(config)), \
                patch.object(self.sn, 'resolve_destination', lambda c: REAL_RESOLVE(c, root=self.root, ownership=False)), \
                patch('builtins.print', lambda value: out.append(json.loads(value))):
            self.sn._main()
        return out[0]

    def base_config(self, **changes):
        return dict(dict(enabled=True, woo_origin='https://shop.c5.test', site_key='danks.store',
                         cutoff_iso='2026-12-21T00:00:00+00:00', isolated_target='c5'), **changes)

    def test_worker_resolves_the_declared_target_and_refuses_mismatches(self):
        self.assertEqual(self.main(self.base_config())['destination'], 'isolated:c5')
        production = self.main(self.base_config(woo_origin='https://dankmushrooms.net', isolated_target=None))
        self.assertEqual((production['destination'], production['woo_origin']), ('production', 'https://dankmushrooms.net'))
        with self.assertRaisesRegex(it.IsolatedTargetError, 'woo_origin differs'):
            self.main(self.base_config(woo_origin='https://dankmushrooms.net'))
        with self.assertRaises(SystemExit):
            self.main({k: v for k, v in self.base_config().items() if k != 'woo_origin'})
        with self.assertRaisesRegex(it.IsolatedTargetError, 'No isolated target declaration'):
            self.main(self.base_config(isolated_target='c6'))
        with self.assertRaisesRegex(ValueError, 'reviewed WooCommerce origin'):
            self.main(self.base_config(woo_origin='https://shop.c5.test', isolated_target=None))


if __name__ == '__main__':
    unittest.main()


class ProjectionRequestTests(Targets, unittest.TestCase):
    """The Woo shipment/inventory projection (mp_publication.woo_request) follows the resolved destination."""

    def run_request(self, origin, destination=None):
        import mp_publication
        done = SimpleNamespace(returncode=0, stdout='{"ok": true}\n200')
        with patch('subprocess.run', return_value=done) as run:
            result = mp_publication.woo_request(origin, 'Basic synthetic', 'POST', '/orders/43/shipments',
                                                {'reference': 'r'}, destination=destination)
        return result, run.call_args.args[0]

    def test_production_allow_list_is_unchanged(self):
        import mp_publication
        result, argv = self.run_request('https://danks.store')
        self.assertEqual(result, {'ok': True})
        self.assertNotIn('--cacert', argv)
        self.assertEqual(argv[-1], 'https://danks.store/wp-json/rootedops/v1/orders/43/shipments')
        with self.assertRaises(ValueError):
            mp_publication.woo_request('https://shop.c5.test', 'Basic synthetic', 'POST', '/x')
        with self.assertRaises(ValueError):
            mp_publication.woo_request('https://shop.c5.test', 'Basic synthetic', 'POST', '/x', destination=it.PRODUCTION)

    def test_isolated_destination_accepts_only_its_declared_shop_with_its_ca(self):
        import mp_publication
        dest = it.destination_from_declaration(self.declare())
        result, argv = self.run_request('https://shop.c5.test', dest)
        self.assertEqual(argv[argv.index('--cacert') + 1], DECLARATION['ca_file'])
        self.assertEqual(argv[-1], 'https://shop.c5.test/wp-json/rootedops/v1/orders/43/shipments')
        for origin in ('https://danks.store', 'https://dankmushrooms.net', 'https://other.c5.test'):
            with self.assertRaises(ValueError):
                mp_publication.woo_request(origin, 'Basic synthetic', 'POST', '/x', destination=dest)
