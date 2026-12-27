import sys
from pathlib import Path
from unittest import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrations/commerce'))
from production_order import admission_status
from tax_coverage import plan_coverage, reconcile_coverage


class AdmissionStatusTests(TestCase):
    def test_clover_ceiling_hold_is_actionable_and_remains_unfulfilled(self):
        receipt = dict(revision=1, event_id='a', last_error='above_automatic_admission_limit',
                       state='dead', mushroomprocess=None, erp=None)
        status = admission_status([receipt], {})
        self.assertEqual(status['admission_stage'], 'financial_review')
        self.assertEqual(status['next_step'], 'above_automatic_admission_limit')
        self.assertIn('existing Clover capture', status['review_action'])
        self.assertEqual(status['safe_retry_event_id'], 'a')
        self.assertFalse(status['fulfillment_prerequisites_verified'])

    def test_held_units_await_erp_and_cannot_be_assigned(self):
        receipt = dict(revision=1, event_id='a', last_error='erp_staging:native_pricing',
                       state='dead', mushroomprocess={'status': 'applied'}, erp=None)
        status = admission_status([receipt], dict(mp_status='processing', held_units=3))
        self.assertEqual(status['next_step'], 'erp_staging:native_pricing')
        self.assertFalse(status['fulfillment_prerequisites_verified'])

    def test_missing_reviewed_quote_is_visible_before_inventory_admission(self):
        receipt = dict(revision=1, event_id='a', last_error='tax_review',
                       state='dead', mushroomprocess=None, erp=None)
        status = admission_status([receipt], {})
        self.assertEqual(status['admission_stage'], 'erp_preflight')
        self.assertEqual(status['tax_evidence'], 'review_required')
        self.assertEqual(status['payment_evidence'], 'pending')
        self.assertFalse(status['fulfillment_prerequisites_verified'])

    def test_safe_retry_only_identifies_latest_dead_erp_target_after_applied_inventory(self):
        held = dict(revision=1, event_id='a', last_error='erp_staging:native_pricing',
                    state='dead', mushroomprocess={'status': 'applied'}, erp=None)
        status = admission_status([held], {})
        self.assertEqual(status['admission_stage'], 'erp_order')
        self.assertEqual(status['failed_target'], 'erp')
        self.assertEqual(status['safe_retry_event_id'], 'a')
        newer = dict(held, revision=2, event_id='b', state='pending')
        self.assertIsNone(admission_status([held, newer], {})['safe_retry_event_id'])
        ignored = dict(held, mushroomprocess={'status': 'ignored'})
        self.assertIsNone(admission_status([ignored], {})['safe_retry_event_id'])

    def test_an_older_failure_does_not_hide_the_admitted_order(self):
        failed = dict(revision=1, event_id='a', last_error='tax_review', state='dead', mushroomprocess=None, erp=None)
        admitted = dict(revision=2, event_id='b', last_error=None, state='done',
                        mushroomprocess={'status': 'applied'}, erp={'sales_order': 'SO-1'})
        ledger = dict(sales_order='SO-1', revision=2, mp_status='processing')
        status = admission_status([failed, admitted], ledger)
        self.assertNotEqual(status['next_step'], 'tax_review')
        self.assertIsNone(status['safe_retry_event_id'])
        # The evidence stays readable.
        self.assertEqual(status['superseded_failures'], [dict(event_id='a', revision=1, error='tax_review')])
        # A failure stays in front while the newer receipt is not admitted in both systems, or the ledger is behind it.
        for receipts, facts in (([failed, dict(admitted, erp=None)], ledger), ([failed, admitted], dict(ledger, revision=1)),
                                ([failed, admitted], {}), ([admitted, dict(failed, revision=3)], ledger)):
            self.assertEqual(admission_status(receipts, facts)['superseded_failures'], [])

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

    def test_configured_freight_is_required_and_separately_approved(self):
        policy = dict(approved={'FOOD': 'grocery_food'}, blocked={'POS'})
        self.assertEqual(plan_coverage(policy, {}, shipping_item='FREIGHT')['unclassified'], ['FREIGHT'])
        extension = dict(tax_class='shipping', reviewed_by='synthetic-reviewer', review_reference='freight-1')
        with self.assertRaisesRegex(ValueError, 'Invalid separately reviewed'):
            plan_coverage(policy, {}, extensions={'other': extension}, shipping_item='FREIGHT')
        reviewed = {'FREIGHT': extension}
        plan = plan_coverage(policy, {}, extensions=reviewed, shipping_item='FREIGHT')
        self.assertEqual(reconcile_coverage(policy, {}, expected_digest=plan['review_sha256'],
                                           extensions=reviewed, shipping_item='FREIGHT'),
                         {'FOOD': 'grocery_food', 'FREIGHT': 'shipping'})
        conflict = plan_coverage(policy, {'FREIGHT': 'other_reviewed'},
                                 extensions=reviewed, shipping_item='FREIGHT')
        self.assertEqual(conflict['conflicts'], ['FREIGHT'])

    def test_operator_actions_are_scoped_authenticated_and_redacted(self):
        import json
        from unittest.mock import Mock
        from operator_admission import mount_operator_admission

        inbox = Mock()
        inbox.requeue_held_order.return_value = True
        token = 'synthetic_' + 'A' * 43
        app = mount_operator_admission(Mock(), inbox, Mock(), 'site', token,
                                       lambda *_: dict(ledger={'sales_order': 'private-name'}),
                                       lambda *_: {}, erp_origin='https://erp.danks.store')

        def request(method, path, authorization):
            response = []
            body, = app(dict(REQUEST_METHOD=method, PATH_INFO=path, HTTP_AUTHORIZATION=authorization),
                        lambda status, headers: response.append(status))
            return response[0], json.loads(body)

        event = 'a' * 64
        path = '/operator/admission/51'
        self.assertEqual(request('POST', f'{path}/retry/{event}', 'wrong')[0], '404 Not Found')
        inbox.requeue_held_order.assert_not_called()
        self.assertEqual(request('POST', f'{path}/retry/{event}', 'Bearer ' + token)[0], '202 Accepted')
        inbox.requeue_held_order.assert_called_once_with(('woocommerce', 'site', '51'), event)
        status, body = request('GET', path, 'Bearer ' + token)
        self.assertEqual(status, '200 OK')
        self.assertTrue(body['erp_links']['sales_order'])
        self.assertEqual(body['erp_documents'], {'sales_order': 'https://erp.danks.store/app/sales-order/private-name'})
        self.assertEqual(request('GET', path, 'wrong')[1], {'error': 'not_found'})

    def test_zero_balance_approval_reuses_evidence_and_rejects_drift(self):
        import importlib.util
        root = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location('approve', root / 'scripts/commerce_live_approve.py')
        approve = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(approve)
        scope = dict(enabled=True, not_before_gmt='reviewed', mode='review',
                     approved_orders={'13': dict(enabled=True)})
        proof = dict(commercial_sha256='a' * 64, treatment='promotional_expense',
                     review_reference='REVIEW-13', actor='test')
        reviewed = approve.apply(scope, 'zero-review', '13', **proof)
        self.assertEqual(approve.apply(reviewed, 'zero-review', '13', **proof), reviewed)
        with self.assertRaisesRegex(ValueError, 'differs'):
            approve.apply(reviewed, 'zero-review', '13', **dict(proof, commercial_sha256='b' * 64))
        linked = approve.apply(reviewed, 'zero-invoice', '13', sales_invoice='SI-1', **proof)
        with self.assertRaisesRegex(ValueError, 'one invoice'):
            approve.apply(linked, 'zero-invoice', '13', sales_invoice='SI-2', **proof)
