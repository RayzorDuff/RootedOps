from copy import deepcopy
from datetime import date
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrations/commerce'))
from nexus_monitor import report, window


class NexusMonitorTests(unittest.TestCase):
    def setUp(self):
        self.rule = dict(basis='retail', include_marketplace=False, refunds='net_against_original',
                         threshold_cents=10000, threshold_transactions=None, comparison='more_than',
                         combine='any', warning_percent=80, periods=['current_calendar', 'prior_calendar'],
                         valid_from='2026-01-01', valid_through='2026-12-31',
                         source_reference='synthetic-policy-fixture')
        self.policy = dict(version=1, policy_id='synthetic', required_sources=['woo', 'clover'],
                           jurisdictions={'CO': self.rule})
        span = {'from': '2025-01-01', 'through': '2026-12-13', 'sha256': 'a' * 64}
        self.sale = dict(day='2026-12-01', state='CO', currency='USD', marketplace=False, sale_id='woo:test:1',
                         source_links={'woo': ['order:1'], 'clover': ['payment:1']},
                         amounts=dict(gross=9000, retail=8500, taxable=7000, exempt=1500),
                         count_eligible=dict(gross=True, retail=True, taxable=True, exempt=True),
                         refunds=dict(gross=0, retail=0, taxable=0, exempt=0))
        self.snapshot = dict(version=1, as_of='2026-12-13', coverage={'woo': span, 'clover': span},
                             sales=[self.sale, deepcopy(self.sale)])

    def test_deduplicates_cross_system_sale_and_warns_at_reviewed_threshold(self):
        results = report(self.policy, self.snapshot)['jurisdictions']
        self.assertEqual(len(results), 51)
        self.assertEqual(results['AK']['status'], 'rule_unreviewed')
        self.assertEqual(results['CO']['status'], 'approaching')
        current = results['CO']['periods']['current_calendar']
        self.assertEqual((current['amount_cents'], current['transactions']), (8500, 1))
        self.rule['threshold_cents'] = 8000
        self.assertEqual(report(self.policy, self.snapshot)['jurisdictions']['CO']['status'], 'threshold_met')

    def test_missing_history_cannot_appear_below_threshold(self):
        del self.snapshot['coverage']['clover']
        self.assertEqual(report(self.policy, self.snapshot)['jurisdictions']['CO']['status'], 'history_incomplete')

    def test_independent_ceiling_proves_only_impossible_thresholds(self):
        del self.snapshot['coverage']['clover']
        self.rule['periods'] = ['current_calendar']
        bound = dict(**{'from': '2026-01-01', 'through': '2026-12-13'},
                     basis='gross_before_returns_all_destinations', covered_sources=['woo', 'clover'],
                     source_sha256='b' * 64, review_reference='synthetic-reconciled-ceiling',
                     amount_cents=10000)
        self.snapshot['upper_bounds'] = {'current_calendar': bound}

        def status():
            return report(self.policy, self.snapshot)['jurisdictions']['CO']['status']

        self.assertEqual(status(), 'below_upper_bound')
        self.rule['amount_comparison'] = 'at_least'
        self.assertEqual(status(), 'history_incomplete')
        self.rule.update(threshold_transactions=200, transaction_comparison='at_least')
        bound['amount_cents'] = 9999
        self.assertEqual(status(), 'history_incomplete')
        self.rule['combine'] = 'all'
        self.assertEqual(status(), 'below_upper_bound')
        bound['covered_sources'] = ['woo']
        with self.assertRaisesRegex(ValueError, 'every source'):
            status()

    def test_sales_tax_quarters_can_start_in_march(self):
        self.assertEqual(window('prior_4_complete_quarters', date(2026, 2, 12), first_quarter_month=3),
                         (date(2024, 12, 1), date(2025, 11, 30)))

    def test_no_obligation_requires_business_review_and_complete_measurement(self):
        def observed():
            return report(self.policy, self.snapshot)['jurisdictions']['CO']['collection_readiness']

        self.assertEqual(observed(), 'business_review_missing')
        facts = dict(valid_from='2026-01-01', valid_through='2026-12-31',
                     review_reference='synthetic-review', legal_basis='synthetic-authority',
                     physical_presence='unknown', decision='no_obligation')
        self.policy['business_facts'] = {'CO': facts}
        self.assertEqual(observed(), 'obligation_unresolved')
        facts['physical_presence'] = 'absent'
        self.assertEqual(observed(), 'reviewed_no_obligation')
        self.rule['threshold_cents'] = 8000
        self.assertEqual(observed(), 'registration_review_required')
        facts.update(decision='registered', registration_reference='synthetic-registration',
                     collection_from='2026-12-14')
        self.assertEqual(observed(), 'collection_scheduled')
        facts['collection_from'] = '2026-12-13'
        self.assertEqual(observed(), 'approved_for_collection_review')

    def test_alias_collision_and_special_destination_fail_closed(self):
        self.snapshot['sales'][1]['sale_id'] = 'external:2'
        with self.assertRaisesRegex(ValueError, 'competing canonical sales'):
            report(self.policy, self.snapshot)
        self.snapshot['sales'] = [dict(self.sale, state='AA')]
        with self.assertRaisesRegex(ValueError, 'outside the supported geographic'):
            report(self.policy, self.snapshot)

    def test_refunds_and_marketplace_scope_change_amount(self):
        first = deepcopy(self.sale)
        first['refunds']['retail'] = 1000
        second = dict(self.sale, sale_id='market:1', marketplace=True, source_links={'woo': ['market:1']})
        self.snapshot['sales'] = [first, second]
        self.assertEqual(report(self.policy, self.snapshot)['jurisdictions']['CO']['status'], 'below_in_snapshot')
        self.rule['include_marketplace'] = True
        self.assertEqual(report(self.policy, self.snapshot)['jurisdictions']['CO']['status'], 'threshold_met')
