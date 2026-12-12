import sys
from pathlib import Path
from unittest import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrations/commerce'))
from production_order import admission_status
from tax_coverage import plan_coverage, reconcile_coverage


class AdmissionStatusTests(TestCase):
    def test_held_units_await_erp_and_cannot_be_assigned(self):
        receipt = dict(revision=1, event_id='a', last_error='erp_staging:native_pricing',
                       state='dead', mushroomprocess={'status': 'applied'}, erp=None)
        status = admission_status([receipt], dict(mp_status='processing', held_units=3))
        self.assertEqual(status['next_step'], 'erp_staging:native_pricing')
        self.assertFalse(status['fulfillment_prerequisites_verified'])

    def test_coverage_blocks_drift_and_supports_reviewed_new_items(self):
        policy = dict(approved={'old': 'grocery_food'}, blocked={'POS'})
        extensions = dict(new=dict(tax_class='other_reviewed', reviewed_by='reviewer',
                                   review_reference='review-1'))
        plan = plan_coverage(policy, {}, required=['new'], extensions=extensions)
        self.assertEqual(reconcile_coverage(policy, {}, expected_digest=plan['review_sha256'],
                                           required=['new'], extensions=extensions),
                         {'old': 'grocery_food', 'new': 'other_reviewed'})
        with self.assertRaisesRegex(ValueError, 'changed'):
            reconcile_coverage(policy, {'old': 'cultivation_supply'}, expected_digest=plan['review_sha256'],
                               required=['new'], extensions=extensions)
