"""ERPNext accepts a second processor only when two reviewed settings name it."""
import hmac
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'erpnext/apps/rootedops_commerce'))

from rootedops_commerce import capture_processors as processors

SECOND = dict(enabled=True, merchant_id='SECOND', environment='sandbox', reference_type='simulated_payment',
              evidence_hmac='s' * 40, company='Synthetic', clearing_account='Second Clearing')


def conf(**second):
    return {
        'commerce_clover_capture_pilot': dict(enabled=True, merchant_id='FIRST', evidence_hmac='c' * 40,
                                              company='Synthetic', clearing_account='Clearing'),
        'commerce_cash_accounting': dict(evidence_hmac='m' * 40),
        'commerce_routine_order': dict(version=1, enabled=True, policy_id='p', site_key='shop', erp_site='erp.invalid',
                                       valid_from='2026-01-01', valid_through=None, merchant_id='FIRST',
                                       clearing_account='Clearing', cash=dict(cash_account='Cash Box')),
        'commerce_capture_processors': {'simulated': dict(SECOND, **second)},
    }


class Settings(unittest.TestCase):
    def test_complete_settings_are_accepted_and_absence_changes_nothing(self):
        self.assertEqual(processors.additional(conf())['simulated']['merchant_id'], 'SECOND')
        self.assertEqual(processors.additional({}), {})

    def test_shared_key_or_account_incomplete_or_reserved_is_refused(self):
        for change in (dict(evidence_hmac='c' * 40), dict(evidence_hmac='m' * 40), dict(evidence_hmac='short'),
                       dict(clearing_account='Clearing'), dict(clearing_account='Cash Box'), dict(merchant_id=''),
                       dict(environment='live'), dict(enabled='yes'), dict(extra='x')):
            with self.subTest(change=change), self.assertRaises(ValueError):
                processors.additional(conf(**change))
        for name in ('clover', 'cash', 'no_payment_required', 'Bad-Name'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                processors.additional({'commerce_capture_processors': {name: SECOND}})
        with self.assertRaises(ValueError):
            processors.additional({'commerce_capture_processors': {'one': SECOND, 'two': SECOND}})

    def test_policy_admits_only_named_processors(self):
        policy = dict(merchant_id='FIRST', clearing_account='Clearing',
                      processors={'simulated': dict(merchant_id='SECOND', clearing_account='Second Clearing'), 'cash': {}})
        self.assertEqual(processors.policy_account('clover', policy), ('FIRST', 'Clearing'))
        self.assertEqual(processors.policy_account('simulated', policy), ('SECOND', 'Second Clearing'))
        self.assertEqual([processors.admitted(name, policy) for name in ('clover', 'simulated', 'other', 'cash', None)],
                         [True, True, False, False, False])
        with self.assertRaises(ValueError):
            processors.policy_account('other', policy)

    def test_receipt_identity_keeps_clover_and_separates_processors(self):
        data = dict(processor='clover', provider_environment='sandbox', merchant_id='M', payment_id='P')
        self.assertEqual(processors.receipt_identity(data), ('clover_capture', ['sandbox', 'M', 'P']))
        self.assertEqual(processors.receipt_identity(dict(data, processor='simulated')),
                         ('processor_capture', ['simulated', 'sandbox', 'M', 'P']))

    def test_restores_drop_the_settings(self):
        for name in ('scripts/commerce_restore.py', 'scripts/full_restore.py'):
            self.assertIn("'commerce_capture_processors'", (ROOT / name).read_text())


class SignedEvidence(unittest.TestCase):
    def verify(self, settings, site='erp.invalid', key='s' * 40, **change):
        data = dict(provider='woocommerce', site_key='shop', processor='simulated', merchant_id='SECOND', payment_id='P-1',
                    provider_environment='sandbox', verification='verified_adapter', state='captured',
                    processor_reference_type='simulated_payment', refunded_amount='0.00', routine_policy_id='p')
        data.update(change)
        settings['commerce_routine_order']['erp_site'] = site
        fake = MagicMock()
        fake.local = SimpleNamespace(site=site, request=None)
        fake.conf, fake.parse_json = settings, json.loads
        fake.whitelist = lambda **_: (lambda function: function)
        with patch.dict(sys.modules, {'frappe': fake}):
            from rootedops_commerce import clover_payment, live_order, routine_order
            with patch.object(clover_payment, 'frappe', fake), patch.object(routine_order, 'frappe', fake), \
                    patch.object(live_order, 'frappe', fake), patch.object(live_order, 'WOO_SITE', 'shop'):
                proof = hmac.digest(key.encode(), clover_payment.canonical(data), 'sha256').hex()
                return clover_payment.verified_config(data, proof)

    def test_second_processor_uses_its_own_settings(self):
        self.assertEqual(self.verify(conf())['clearing_account'], 'Second Clearing')
        self.assertEqual(self.verify(conf(environment='production'), site='erp.danks.store',
                                     provider_environment='production')['merchant_id'], 'SECOND')

    def test_anything_unconfigured_or_mismatched_is_refused(self):
        bare = conf()
        del bare['commerce_capture_processors']
        for settings, change in (
                (bare, {}), (conf(enabled=False), {}), (conf(), dict(processor='other')), (conf(), dict(processor=None)),
                (conf(), dict(merchant_id='FIRST')), (conf(), dict(key='c' * 40)), (conf(), dict(state='authorized')),
                (conf(), dict(provider_environment='production')), (conf(), dict(refunded_amount='1.00')),
                (conf(), dict(processor_reference_type='clover_ecommerce_charge')), (conf(environment='production'), {}),
                (conf(), dict(site='erp.danks.store')),
                (conf(), dict(processor='clover', key='c' * 40, merchant_id='FIRST'))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.verify(settings, **change)

    def test_clover_is_unchanged(self):
        self.assertEqual(self.verify(conf(), key='c' * 40, processor='clover', merchant_id='FIRST',
                                     processor_reference_type='clover_ecommerce_charge')['clearing_account'], 'Clearing')


if __name__ == '__main__':
    unittest.main()
