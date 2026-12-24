"""Year boundary with standing policies: synthetic fixtures through the real checkout and ERP validators."""
from datetime import date, datetime, timezone
import copy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from test_commerce_policy_renewal_runtime import RenewedPolicyRuntimeTests  # noqa: E402
from test_commerce_policy_renewal import _sample_worker_config  # noqa: E402
from checkout_tax import policy_for_paid_order, digest, KEY_ENV, META  # noqa: E402
from checkout_co_gis import determine  # noqa: E402
from destination_jurisdiction import address_identity  # noqa: E402
import test_commerce_dynamic_co as dynamic  # noqa: E402
from orders import OrderReview  # noqa: E402
import completion_policy  # noqa: E402
import commerce_policy_renewal as renewal  # noqa: E402

Base = RenewedPolicyRuntimeTests
del RenewedPolicyRuntimeTests  # Do not collect the dated-renewal cases twice.

YEAR_BOUNDARY = ('2026-12-31', '2027-01-01', '2027-07-01', '2028-01-01')


class StandingCheckoutTests(Base):
    def setUp(self):
        super().setUp()
        self.standing, self.meta = renewal.build_standing(
            self.config, authorization_reference='owner-2026-12-23', new_tax_policy_id='synthetic-standing',
            new_routine_policy_id=None, review_due='2027-12-01')

    def test_checkout_and_admission_continue_across_years(self):
        self.assertTrue(self.meta['standing_paths'])
        for day in YEAR_BOUNDARY:
            with self.subTest(day=day):
                order, proof = self.on(day, self.standing)
                self.assertTrue(self.admit(order, proof, day, self.standing['channel_tax_policy']))

    def test_revocation_and_a_real_end_date_still_stop_checkout(self):
        for change in (dict(valid_through='2027-03-31'), dict(enabled=False)):
            config = copy.deepcopy(self.standing)
            config['channel_tax_policy'].update(change)
            with self.assertRaises((OrderReview, ValueError)):
                order, proof = self.on('2027-04-01', config)
                self.admit(order, proof, '2027-04-01', config['channel_tax_policy'])
        missing = copy.deepcopy(self.standing)
        del missing['channel_tax_policy']['valid_through']
        with self.assertRaises((OrderReview, ValueError, KeyError)):
            self.on('2027-01-02', missing)

    def test_proof_under_the_old_digest_stays_valid(self):
        order, proof = self.on('2026-12-31', self.config)
        current = self.standing['channel_tax_policy']
        paid = dict(order, meta_data=[dict(key=META, value=json.dumps(proof))])
        previous = policy_for_paid_order(paid, current, self.standing['channel_tax_policy_history'])
        self.assertEqual(digest(previous), digest(self.config['channel_tax_policy']))
        self.assertTrue(self.admit(order, proof, '2026-12-31', previous))


class StandingToolTests(unittest.TestCase):
    def stage(self, source=None, **changes):
        options = dict(authorization_reference='owner-2026-12-23', new_tax_policy_id='standing-tax-v1',
                       new_routine_policy_id='standing-routine-v1', new_guided_policy_id='standing-guided-v1')
        return renewal.build_standing(source or _sample_worker_config(), **dict(options, **changes))

    def test_only_the_shared_sunset_is_removed(self):
        source = _sample_worker_config()
        source['channel_tax_policy']['no_collection']['TX']['valid_through'] = '2027-06-30'
        candidate, meta = self.stage(source, keep_expiry=['channel_tax_policy.pickup.local_pickup:1'])
        self.assertIsNone(candidate['channel_tax_policy']['valid_through'])
        self.assertIsNone(candidate['routine_order_policy']['valid_through'])
        self.assertEqual(candidate['channel_tax_policy']['no_collection']['TX']['valid_through'], '2027-06-30')
        self.assertEqual(candidate['channel_tax_policy']['pickup']['local_pickup:1']['valid_through'], '2026-12-31')
        self.assertEqual(len(meta['kept_expiry']), 2)
        self.assertEqual(candidate['routine_order_policy']['tax_policy_id'], 'standing-tax-v1')
        with self.assertRaisesRegex(ValueError, 'never used'):
            self.stage(new_tax_policy_id=source['channel_tax_policy']['policy_id'])

    def test_audit_warns_instead_of_failing_in_later_years(self):
        candidate, _ = self.stage(review_due='2027-11-01', rdf_sales_year=2026, rdf_review_reference='sales-2026')
        report = renewal.audit_configs(candidate, as_of=date(2028, 1, 1))
        self.assertEqual(report['failures'], [])
        codes = {row['code'] for row in report['warnings']}
        self.assertTrue({'review_due', 'rdf_prior_year_confirmation_due'} <= codes)
        report = renewal.audit_configs(candidate, as_of=date(2027, 1, 1))
        self.assertNotIn('rdf_prior_year_confirmation_due', {row['code'] for row in report['warnings']})

    def test_an_announced_rate_needs_its_rate_id_first(self):
        source = _sample_worker_config()
        source['channel_tax_policy']['co_gis']['authorities'] = {
            'county:a': dict(name='Larimer', tax_types=dict(Sales=dict(rate_ids={'0.0105': '7'})))}
        candidate, _ = self.stage(source)
        audit = lambda: [row['code'] for row in renewal.audit_configs(
            candidate, as_of=date(2027, 1, 1), expected_rates=['Larimer=0.0135'])['failures']]
        self.assertIn('upcoming_rate_unregistered', audit())
        candidate, _ = self.stage(source, add_rates=['county:a,Sales,0.0135,8'])
        rates = candidate['channel_tax_policy']['co_gis']['authorities']['county:a']['tax_types']['Sales']['rate_ids']
        self.assertEqual(rates, {'0.0105': '7', '0.0135': '8'})
        with self.assertRaisesRegex(ValueError, 'different Woo row'):
            self.stage(source, add_rates=['county:a,Sales,0.0105,9'])
        self.assertNotIn('upcoming_rate_unregistered', audit())

    def test_completion_policy_without_an_end(self):
        block = dict(enabled=True, version=1, policy_id='paid-standing', reviewer='r', review_reference='ref',
                     valid_from='2026-12-01T00:00:00Z', valid_through=None, review_due='2027-12-01')
        policy = completion_policy.load_paid(dict(paid_completion=block))
        completion_policy.require_current(policy, datetime(2031, 1, 1, tzinfo=timezone.utc))
        with self.assertRaises(completion_policy.PolicyInactive):
            completion_policy.require_current(policy, datetime(2026, 11, 1, tzinfo=timezone.utc))
        del block['valid_through']
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            completion_policy.load_paid(dict(paid_completion=block))


class StandingRoutinePolicyTests(unittest.TestCase):
    def test_erp_routine_policy_window(self):
        with patch.dict(sys.modules, {'frappe': MagicMock()}):
            from rootedops_commerce import routine_order
            self.assertTrue(routine_order._valid_window(dict(valid_from='2026-01-01', valid_through=None)))
            self.assertFalse(routine_order._valid_window(dict(valid_from='2026-01-01')))
            self.assertFalse(routine_order._valid_window(dict(valid_from=None, valid_through=None)))
            self.assertFalse(routine_order._valid_window(dict(valid_from='2026-02-01', valid_through='2026-01-01')))


class LarimerRateChangeTests(unittest.TestCase):
    """Synthetic GIS answers: the county rate changes on 1 January and food stays exempt."""

    def setUp(self):
        _, config, rule, _ = dynamic.fixtures()
        self.policy = dynamic.settings(config, rule)
        self.county = 'county:' + dynamic.geographic_id('Larimer')
        self.policy['co_gis']['authorities'][self.county] = dict(name='Larimer', tax_types=dict(
            Sales=dict(account_head='Larimer Sales Liability', rate_ids={'0.0105': '91'})))

    def provider(self, address, day, kind):
        result = dynamic.location(dict(address, city='Johnstown'), day, kind)
        rate = dynamic.Decimal('0.0135' if day >= '2027-01-01' else '0.0105')
        county = dict(level='county', id=self.county.split(':')[1], name='Larimer', tax_type='Sales',
                      answer='exempt' if kind == 623 else 'taxable', rate=rate)
        taxes = [row for row in result['taxes'] if row['level'] != 'county'] + [county]
        return dict(result, matched_address_ref=address_identity(address)[1], taxes=taxes,
                    total_rate=sum(row['rate'] for row in taxes if row['answer'] == 'taxable'))

    def rates(self, day, item):
        address, reference = address_identity(dynamic.destination('Johnstown'))
        evidence, rule = determine(self.policy, address, reference, day, 'local_pickup:2', [item], False,
                                   self.provider)
        return evidence, {dynamic.Decimal(row['rate_percent']) for row in rule['rates'].values()}

    def test_new_county_rate_needs_its_row_and_food_stays_exempt(self):
        self.assertIn(dynamic.Decimal('1.05'), self.rates('2026-12-31', 'KIT')[1])
        with self.assertRaisesRegex(OrderReview, 'colorado_gis_review'):
            self.rates('2027-01-01', 'KIT')
        self.assertNotIn(dynamic.Decimal('1.35'), self.rates('2027-01-01', 'FOOD')[1])
        self.policy['co_gis']['authorities'][self.county]['tax_types']['Sales']['rate_ids']['0.0135'] = '92'
        evidence, rates = self.rates('2027-01-01', 'KIT')
        self.assertIn(dynamic.Decimal('1.35'), rates)
        self.assertEqual(evidence['day'], '2027-01-01')


if __name__ == '__main__':
    unittest.main()
