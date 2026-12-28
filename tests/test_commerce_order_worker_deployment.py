import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from commerce_order_worker_env import ROLES, project  # noqa: E402

SYSTEMD = ROOT / 'config' / 'systemd'
VALUES = dict(
    COMMERCE_LIVE_INBOX_DSN='postgresql://inbox@127.0.0.1/inbox',
    COMMERCE_LIVE_MP_DSN='postgresql://mp@127.0.0.1/mp',
    COMMERCE_LIVE_WEBHOOK_SECRET='w' * 40,
    COMMERCE_ORDER_OPERATOR_TOKEN='o' * 50,
    COMMERCE_OPERATOR_INBOX_DSN='postgresql://read_inbox@127.0.0.1/inbox',
    COMMERCE_OPERATOR_MP_DSN='postgresql://read_mp@127.0.0.1/mp',
    ERP_AUTHORIZATION='token synthetic:synthetic',
    COMMERCE_CAPTURE_EVIDENCE_KEY='c' * 40,
    COMMERCE_CHANNEL_TAX_EVIDENCE_KEY='t' * 40,
    CLOVER_LIVE_MERCHANT_ID='SYNTHETICMERCHANT',
    CLOVER_LIVE_PRIVATE_KEY='k' * 40,
    SHIPPING_UNRELATED_SECRET='must-not-copy',
)


class OrderWorkerEnvTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.source = self.root / '.env'

    def tearDown(self):
        self.dir.cleanup()

    def write(self, values=VALUES, mode=0o600, extra=''):
        self.source.write_text(''.join(f'{k}={v}\n' for k, v in values.items()) + extra)
        os.chmod(self.source, mode)

    def projected(self, role):
        destination = self.root / f'{role}.env'
        project(self.source, destination, role)
        self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o600)
        return dict(line.split('=', 1) for line in destination.read_text().splitlines())

    def test_roles_are_isolated_capabilities(self):
        self.write()
        receiver, worker, operator = (self.projected(r) for r in ('receiver', 'worker', 'operator'))
        self.assertEqual(set(receiver), {'COMMERCE_LIVE_INBOX_DSN', 'COMMERCE_LIVE_WEBHOOK_SECRET',
                                         'COMMERCE_PRODUCTION_ORDER_PILOT'})
        self.assertNotIn('COMMERCE_LIVE_WEBHOOK_SECRET', worker)
        self.assertNotIn('COMMERCE_LIVE_WEBHOOK_SECRET', operator)
        self.assertEqual(operator['COMMERCE_LIVE_INBOX_DSN'], VALUES['COMMERCE_OPERATOR_INBOX_DSN'])
        self.assertEqual(operator['COMMERCE_LIVE_MP_DSN'], VALUES['COMMERCE_OPERATOR_MP_DSN'])
        self.assertNotIn('ERP_AUTHORIZATION', operator)
        self.assertNotIn('CLOVER_LIVE_PRIVATE_KEY', operator)
        self.assertNotIn('COMMERCE_ORDER_OPERATOR_TOKEN', worker)
        self.assertTrue(all('SHIPPING_UNRELATED' not in k for r in (receiver, worker, operator) for k in r))

    def test_gift_worker_projects_no_capture_or_resolver_credentials(self):
        self.write(extra='COMMERCE_JURISDICTION_EVIDENCE_KEY=' + 'a' * 40 + '\n')
        self.assertEqual(set(self.projected('gift-worker')),
                         {'COMMERCE_LIVE_INBOX_DSN', 'COMMERCE_LIVE_MP_DSN', 'ERP_AUTHORIZATION',
                          'COMMERCE_CHANNEL_TAX_EVIDENCE_KEY', 'COMMERCE_PRODUCTION_ORDER_PILOT'})

    def test_order_worker_identity_replaces_the_shared_erp_key_for_workers_only(self):
        self.write(extra='COMMERCE_ORDER_ERP_AUTHORIZATION=token dedicated:worker\n')
        for role in ('worker', 'gift-worker'):
            projected = self.projected(role)
            self.assertEqual(projected['ERP_AUTHORIZATION'], 'token dedicated:worker')
            self.assertNotIn('COMMERCE_ORDER_ERP_AUTHORIZATION', projected)
        self.assertNotIn('dedicated', json.dumps(self.projected('operator')))
        self.write({k: v for k, v in VALUES.items() if k != 'ERP_AUTHORIZATION'},
                   extra='COMMERCE_ORDER_ERP_AUTHORIZATION=token dedicated:worker\n')
        self.assertEqual(self.projected('worker')['ERP_AUTHORIZATION'], 'token dedicated:worker')

    def test_notifications_role_uses_woo_api_only_without_smtp_credentials(self):
        self.write(extra='WOO_AUTHORIZATION=Basic d2NfY29uc3VtZXI6d2Nfc2VjcmV0\n'
                         'COMMERCE_WOO_FULFILLMENT_AUTHORIZATION=Basic d3BfYXBwX3VzZXI6d3BfYXBwX3Bhc3M=\n'
                         'DOCUMENSO_SMTP_HOST=smtp.example.invalid\n'
                         'DOCUMENSO_SMTP_PASSWORD=must-not-copy\n')
        projected = self.projected('notifications')
        self.assertEqual(set(projected), {'COMMERCE_LIVE_MP_DSN', 'WOO_AUTHORIZATION',
                                          'COMMERCE_PRODUCTION_ORDER_PILOT'})
        self.assertEqual(projected['WOO_AUTHORIZATION'], 'Basic d3BfYXBwX3VzZXI6d3BfYXBwX3Bhc3M=')
        self.assertNotIn('COMMERCE_WOO_FULFILLMENT_AUTHORIZATION', projected)
        self.assertNotIn('ERP_AUTHORIZATION', projected)
        self.assertNotIn('CLOVER_LIVE_PRIVATE_KEY', projected)
        self.assertNotIn('COMMERCE_LIVE_INBOX_DSN', projected)
        self.assertNotIn('COMMERCE_ORDER_OPERATOR_TOKEN', projected)
        self.assertTrue(all('SMTP' not in k and 'FROM' not in k for k in projected))

    def test_notifications_login_replaces_the_shared_one_when_set(self):
        self.write(extra='COMMERCE_WOO_FULFILLMENT_AUTHORIZATION=Basic d3BfYXBwX3VzZXI6d3BfYXBwX3Bhc3M=\n'
                         'COMMERCE_NOTIFICATIONS_MP_DSN=host=db user=notices\n')
        self.assertEqual(self.projected('notifications')['COMMERCE_LIVE_MP_DSN'], 'host=db user=notices')
        self.assertNotEqual(self.projected('worker')['COMMERCE_LIVE_MP_DSN'], 'host=db user=notices')

    def test_notifications_role_rejects_missing_or_placeholder_fulfillment_auth(self):
        # WooCommerce wc/v3 consumer key alone must NOT satisfy the WordPress fulfillment endpoint role.
        self.write(extra='WOO_AUTHORIZATION=Basic d2NfY29uc3VtZXI6d2Nfc2VjcmV0\n')
        with self.assertRaisesRegex(ValueError, 'Missing order worker settings: COMMERCE_WOO_FULFILLMENT_AUTHORIZATION'):
            project(self.source, self.root / 'notifications.env', 'notifications')
        self.write(extra='COMMERCE_WOO_FULFILLMENT_AUTHORIZATION=CHANGE_ME_APP_PASSWORD\n')
        with self.assertRaisesRegex(ValueError, 'placeholder'):
            project(self.source, self.root / 'notifications.env', 'notifications')

    def test_rejects_unsafe_sources(self):
        self.write(mode=0o640)
        with self.assertRaisesRegex(ValueError, 'Private'):
            project(self.source, self.root / 'x', 'worker')
        self.write(extra='ERP_AUTHORIZATION=token second:value\n')
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            project(self.source, self.root / 'x', 'worker')
        self.write(dict(VALUES, COMMERCE_LIVE_WEBHOOK_SECRET='INJECT_' + 'x' * 40))
        with self.assertRaisesRegex(ValueError, 'placeholder'):
            project(self.source, self.root / 'x', 'receiver')
        self.write(dict(VALUES, COMMERCE_ORDER_OPERATOR_TOKEN='short'))
        with self.assertRaisesRegex(ValueError, 'high entropy'):
            project(self.source, self.root / 'x', 'operator')
        self.write({k: v for k, v in VALUES.items() if k != 'ERP_AUTHORIZATION'})
        with self.assertRaisesRegex(ValueError, 'Missing'):
            project(self.source, self.root / 'x', 'worker')


class OrderUnitContractTests(unittest.TestCase):
    def unit(self, name):
        return (SYSTEMD / name).read_text()

    def test_every_unit_is_gated_isolated_and_credential_free(self):
        for name in ('rootedops-order-admission.service', 'rootedops-order-receiver.service',
                     'rootedops-order-operator.service'):
            text = self.unit(name)
            self.assertRegex(text, r'ConditionPathExists=/run/rootedops/commerce-order-[a-z]+-authorized', name)
            for line in ('User=dankmushrooms', 'Group=dankmushrooms', 'NoNewPrivileges=yes', 'ProtectSystem=strict', 'CapabilityBoundingSet=',
                         'LoadCredential=commerce-order.json:', 'ProtectHome=tmpfs',
                         'BindReadOnlyPaths=/home/dankmushrooms/RootedOps/integrations/commerce'):
                self.assertIn(line, text, name)
            self.assertNotRegex(text, r'(?i)(secret|token|password|key)=\S')

    def test_admission_cannot_overlap_and_is_disabled_after_restore(self):
        service = self.unit('rootedops-order-admission.service')
        timer = self.unit('rootedops-order-admission.timer')
        self.assertIn('Type=oneshot', service)
        self.assertIn('OnUnitInactiveSec=', timer)
        self.assertNotIn('OnCalendar', timer)
        self.assertIn('ConditionPathExists=/run/rootedops/commerce-order-worker-authorized', timer)
        self.assertIn('cycle --config', service)
        self.assertNotIn('WantedBy', timer + service)  # never enabled by installation alone

    def test_roles_use_their_own_environment(self):
        self.assertIn('commerce-order-worker.env', self.unit('rootedops-order-admission.service'))
        self.assertIn('commerce-order-receiver.env', self.unit('rootedops-order-receiver.service'))
        self.assertIn('commerce-order-operator.env', self.unit('rootedops-order-operator.service'))
        self.assertIn(' serve ', self.unit('rootedops-order-receiver.service'))
        self.assertIn(' operator ', self.unit('rootedops-order-operator.service'))

    def test_example_config_is_inert(self):
        config = json.loads((ROOT / 'config' / 'commerce-order.example.json').read_text())
        for key in ('enabled', 'automation_enabled', 'automatic_capture', 'operator_admission_enabled',
                    'publication_enabled', 'shipment_delivery_enabled'):
            self.assertIs(config[key], False, key)
        self.assertIs(config['routine_order_policy']['enabled'], False)
        self.assertIs(config['channel_tax_policy']['enabled'], False)
        self.assertEqual(set(ROLES), {'receiver', 'worker', 'gift-worker', 'operator', 'checkout-tax',
                                      'catalog-tax', 'catalog-participant', 'catalog-requests', 'catalog-metadata',
                                      'tax-metadata', 'postage', 'notifications', 'stock', 'woo-scheduler'})

    def test_unattended_units_compare_the_policy_with_its_activation(self):
        for unit, marker in (('rootedops-commerce-notifications', 'commerce-notifications-authorized'),
                             ('rootedops-order-admission', 'commerce-order-worker-authorized'),
                             ('rootedops-woo-scheduler', 'commerce-woo-scheduler-authorized')):
            service, timer = self.unit(unit + '.service'), self.unit(unit + '.timer')
            self.assertIn(f'LoadCredential=authorized:/run/rootedops/{marker}\n', service)
            self.assertIn(f'ConditionPathExists=/run/rootedops/{marker}\n', service)
            self.assertIn('--authorization %d/authorized', service)
            self.assertNotIn('WantedBy', service + timer)
        # The scheduler can read the order inbox and nothing else.
        self.assertEqual(ROLES['woo-scheduler'], {'required': {'COMMERCE_OPERATOR_INBOX_DSN'}, 'optional': set()})

    def test_stock_publisher_unit_is_gated_and_holds_only_the_stock_dsn(self):
        service = self.unit('rootedops-stock-publisher.service')
        timer = self.unit('rootedops-stock-publisher.timer')
        for setting in ('ConditionPathExists=/run/rootedops/commerce-stock-authorized',
                        'ConditionPathExists=/run/rootedops/commerce-stock.env',
                        'LoadCredential=commerce-stock.env:/run/rootedops/commerce-stock.env',
                        'LoadCredential=authorized:/run/rootedops/commerce-stock-authorized',
                        'LoadCredential=commerce-stock.json:/etc/rootedops/commerce-stock.json',
                        'NoNewPrivileges=yes', 'ProtectSystem=strict', 'commerce_stock_publish_local.py --credentials-dir %d'):
            self.assertIn(setting, service)
        self.assertNotIn('EnvironmentFile', service)
        self.assertNotIn('--worker-env', service)
        self.assertIn('OnUnitInactiveSec=60s', timer)
        self.assertNotIn('WantedBy', service + timer)
        self.assertEqual(ROLES['stock'], {'required': {'COMMERCE_STOCK_MP_DSN'}, 'optional': set()})

    def test_catalog_participant_unit_is_gated_and_hardened(self):
        service = self.unit('rootedops-catalog-participant@.service')
        for setting in ('ConditionPathExists=/run/rootedops/catalog-participant-%i-authorized',
                        'ConditionPathExists=/run/rootedops/catalog-participant-%i.json',
                        'User=dankmushrooms', 'Group=dankmushrooms', 'NoNewPrivileges=yes', 'ProtectSystem=strict',
                        'CapabilityBoundingSet=', 'commerce_catalog_participant.py'):
            self.assertIn(setting, service)
        self.assertNotIn('WantedBy', service)

    def test_checkout_listens_apart_from_admission_and_requires_volatile_authorization(self):
        service = self.unit('rootedops-checkout-tax.service')
        for setting in ('ConditionPathExists=/run/rootedops/commerce-checkout-tax-authorized',
                        'User=dankmushrooms', 'Group=dankmushrooms', 'ProtectHome=tmpfs', 'checkout_tax.py --config'):
            self.assertIn(setting, service)
        role = ROLES['checkout-tax']
        self.assertEqual(role['required'], {'COMMERCE_CHECKOUT_TAX_TOKEN', 'COMMERCE_CHECKOUT_TAX_EVIDENCE_KEY'})
        self.assertEqual(role['optional'], {'COMMERCE_CATALOG_ERP_READ_AUTHORIZATION', 'COMMERCE_CATALOG_ERP_ORIGIN',
                                            'COMMERCE_JURISDICTION_EVIDENCE_KEY',
                                            'COMMERCE_CHECKOUT_RESOLVER_TOKEN', 'COMMERCE_CO_TTR_API_TOKEN',
                                            'COMMERCE_CHECKOUT_CATALOG_RUNTIME',
                                            'COMMERCE_CO_ADMIN_METADATA_CACHE',
                                            'COMMERCE_TAX_METADATA_URL', 'COMMERCE_TAX_METADATA_TOKEN'})


if __name__ == '__main__':
    unittest.main()
