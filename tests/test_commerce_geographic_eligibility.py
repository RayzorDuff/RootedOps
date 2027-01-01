from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'erpnext/apps/rootedops_commerce'))
from rootedops_commerce.geographic_eligibility import ACTIONS, evaluate, evaluate_cart, policy_revision


def reviewed(mode='exclude'):
    rules = {action: dict(mode='unrestricted', jurisdictions=[]) for action in ACTIONS}
    rules['shipping'] = dict(mode=mode, jurisdictions=['US-OR'] if mode in ('include', 'exclude') else [])
    return dict(version=1, item='SYNTHETIC', effective_from='2026-12-01', review_expires='2026-12-31',
                reviewer='synthetic@example.invalid', reference='Ordinary synthetic fixture',
                prior_revision=None, rules=rules)


class GeographicEligibilityTest(unittest.TestCase):
    def test_mixed_cart_inclusion_exclusion_and_address_change(self):
        for mode, expected in (('exclude', 'ineligible'), ('include', 'eligible')):
            with self.subTest(mode=mode):
                policy = reviewed(mode)
                lines = [('SYNTHETIC', policy), ('OTHER', None)]
                result = evaluate_cart(lines, 'shipping', 'US', 'OR', '2026-12-13')
                self.assertEqual([row['status'] for row in result], [expected, 'review_required'])
                changed = evaluate('SYNTHETIC', policy, 'shipping', 'US', 'CO', '2026-12-13')
                self.assertNotEqual(changed['status'], expected)
                self.assertEqual(evaluate('SYNTHETIC', policy, 'shipping', 'US', None, '2026-12-13')['reason'],
                                 'subdivision_missing')
                self.assertEqual(evaluate('SYNTHETIC', policy, 'pickup', 'US', 'OR', '2026-12-13')['status'],
                                 'eligible')

    def test_dispatch_requires_current_review_and_retains_accepted_identity(self):
        original = policy_revision(reviewed())
        updated = dict(reviewed('pending'), prior_revision=original)
        self.assertEqual(evaluate('SYNTHETIC', updated, 'shipping', 'US', 'CO', '2026-12-13',
                                  accepted_revision=original)['reason'], 'policy_changed_after_acceptance')
        self.assertEqual(evaluate('SYNTHETIC', updated, 'shipping', 'US', 'CO', '2026-12-13')['reason'],
                         'compliance_pending')
        self.assertEqual(evaluate('SYNTHETIC', updated, 'shipping', 'US', 'CO', '2027-01-01')['reason'],
                         'review_expired')
