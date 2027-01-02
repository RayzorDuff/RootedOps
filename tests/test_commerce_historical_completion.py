"""Reviewed batch completion of orders older than the standing policies. Synthetic evidence only."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import test_commerce_paid_completion as paid  # noqa: E402
import test_commerce_zero_balance_policy as zero  # noqa: E402
import commerce_historical_completion as runner  # noqa: E402
import completion_clearance  # noqa: E402
import completion_policy  # noqa: E402
import historical_completion as history  # noqa: E402
import shipment_notifications as notifications  # noqa: E402

MANIFEST = dict(version=1, orders=['99', '98'], suppress_email=True, reviewer='owner', reference='batch-1')
CASH_KEY = 'd' * 64
LATE = dict(valid_from='2024-05-01T00:00:00Z', valid_through=None)  # Both synthetic orders are older than this.


class HistoricalCompletionTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {'ROOTEDOPS_PAID_COMPLETION_KEY': paid.KEY,
                                      'ROOTEDOPS_ZERO_BALANCE_KEY': zero.KEY})
        env.start()
        self.addCleanup(env.stop)
        self.policies = dict(
            paid=completion_policy.load_paid(dict(paid_completion=dict(paid.POLICY, **LATE))),
            zero_balance=completion_policy.load(dict(zero_balance_completion=dict(zero.BLOCK, **LATE))))
        free = dict(zero.ORDER, order_id='98', total='0.00')
        paid_remote = dict(paid.woo(self.policies['paid']), completion_email_suppression=True)
        free_remote = zero.remote(completion_email_suppression=True, zero_balance_check=completion_policy.site_check(
            self.policies['zero_balance']['policy_id'], zero.KEY))
        self.loaded = [(paid.snapshot(), paid_remote), (free, free_remote)]
        self.records = zero.FakeRecords()
        self.records.available = lambda: True
        import sqlite3
        self.db = sqlite3.connect(':memory:')
        notifications.init_ledger(self.db)
        self.delivered, self.signed, self.cutoff = [], [], zero.CUTOFF
        self.manifest = history.read_manifest(dict(MANIFEST))

    def authorize(self, *args, policy, suppress_email=False):
        self.signed.append(suppress_email)
        return dict(body='synthetic', mac='synthetic')

    def preview(self, **changes):
        options = dict(manifest=self.manifest, policies=self.policies, origin=zero.ORIGIN, cutoff_iso=self.cutoff,
                       authorize_paid=self.authorize)
        return history.preview(self.db, self.records, self.loaded, **dict(options, **changes))

    def apply(self, plan, confirm=None):
        def deliver(order_id, payload):
            self.delivered.append(order_id)
            return dict(status='recorded', event_key=payload['event_key'], order_status='completed',
                        order_completed=True, woo_completed_email_suppressed=True)
        return history.apply(self.db, self.records, self.loaded, plan=plan, confirm=confirm or plan['confirm'],
                             manifest=self.manifest, policies=self.policies, origin=zero.ORIGIN,
                             cutoff_iso=self.cutoff, deliver=deliver, reconcile=None,
                             authorize_paid=self.authorize, authorize_zero=self.authorize)

    def test_preview_changes_nothing_and_apply_completes_each_order_once(self):
        plan = self.preview()
        self.assertEqual([row['action'] for row in plan['orders']], ['complete', 'complete'], plan)
        self.assertEqual((plan['ready'], plan['exceptions'], plan['ready_total']), (2, 0, '10.00'))
        self.assertEqual((self.delivered, self.records.audit), ([], []))
        with self.assertRaises(notifications.NotificationBlocked):
            self.apply(plan, confirm='0' * 64)
        self.assertEqual(self.delivered, [])
        results = self.apply(plan)
        self.assertEqual([row['completion'] for row in results], ['completed', 'completed'], results)
        self.assertEqual(self.delivered, ['99', '98'])
        self.assertTrue(self.signed and all(self.signed[-2:]))
        # The installed policies are not changed.
        self.assertEqual(self.policies['paid']['start'].year, 2024)
        self.assertEqual(self.policies['paid']['start'].month, 5)

    def test_exceptions_stay_and_do_not_stop_the_rest(self):
        self.policies['paid']['exceptions'] = {'99': 'known dispute'}
        self.manifest = history.read_manifest(dict(MANIFEST, orders=['99', '98', '97']))
        plan = self.preview()
        self.assertEqual([row.get('reason') for row in plan['orders']],
                         ['policy_exception', None, 'not_eligible_or_unreadable'])
        self.apply(plan)
        self.assertEqual(self.delivered, ['98'])

    def test_adverse_payment_wrong_treatment_and_old_plugin_are_refused(self):
        def refuse(*args, **kwargs):
            raise ValueError('Adverse payment signal')
        self.records.treatment = 'unreviewed'
        plan = self.preview(authorize_paid=refuse)
        self.assertEqual([row['reason'] for row in plan['orders']], ['payment_review', 'policy_treatment'])
        del self.loaded[0][1]['completion_email_suppression']
        self.assertEqual(self.preview()['orders'][0]['reason'], 'woo_plugin_cannot_suppress_email')
        self.manifest['suppress_email'] = False
        self.assertEqual(self.preview()['orders'][0]['completion_email'], 'already_sent')
        for receipt in self.loaded[0][1]['events'].values():
            receipt['status'] = 'recorded'
        self.assertEqual(self.preview()['orders'][0]['completion_email'], 'will_send')

    def cash_order(self, **change):
        """One delivered order whose cash receipt ERPNext has posted, older than the cash policy."""
        block = dict(paid.POLICY, policy_id='cash-orders-2027', **LATE)
        self.policies['cash'] = completion_policy.load_cash(dict(cash_completion=block))
        digest = completion_clearance.cash_digest(paid.RECEIPT, '10.00')
        snap = dict(paid.snapshot(), payment_mode='cash', payment_digest=digest, processor_payment_id=None,
                    cash_receipt_id=paid.RECEIPT)
        snap.update(change)
        remote = dict(paid.woo(self.policies['paid']), completion_email_suppression=True,
                      cash_completion_check=completion_policy.site_check('cash-orders-2027', CASH_KEY, 'standing-cash-v1'))
        del remote['paid_completion_check']
        self.loaded = [(snap, remote)]
        self.manifest = history.read_manifest(dict(MANIFEST, orders=['99']))

    def test_cash_order_is_completed_once_from_its_receipt_and_never_from_clover(self):
        def no_clover(*args, **kwargs):
            raise AssertionError('A cash order must not ask Clover')
        payloads = []

        def deliver(order_id, payload):
            payloads.append(payload)
            return dict(status='recorded', event_key=payload['event_key'], order_status='completed')

        def apply(plan):
            return history.apply(self.db, self.records, self.loaded, plan=plan, confirm=plan['confirm'],
                                 manifest=self.manifest, policies=self.policies, origin=zero.ORIGIN,
                                 cutoff_iso=self.cutoff, deliver=deliver, reconcile=None, authorize_paid=no_clover)
        with patch.dict(os.environ, {'ROOTEDOPS_CASH_COMPLETION_KEY': CASH_KEY}):
            self.cash_order()
            plan = self.preview(authorize_paid=no_clover)
            self.assertEqual((plan['orders'][0]['mode'], plan['orders'][0]['action']), ('cash', 'complete'), plan)
            self.assertEqual(payloads, [])
            self.assertEqual([row['completion'] for row in apply(plan)], ['completed'])
            claims = json.loads(payloads[0]['clearance']['body'])
            self.assertEqual((claims['scope'], claims['receipt_id'], claims['suppress_email']),
                             ('standing-cash-v1', paid.RECEIPT, True))
            self.assertNotIn('merchant', claims)
            apply(plan)
            self.assertEqual(len(payloads), 1)  # A repeat sends nothing.
            self.assertEqual(self.policies['cash']['start'].month, 5)  # The standing start date did not move.

    def test_cash_order_without_policy_receipt_or_delivery_is_refused(self):
        with patch.dict(os.environ, {'ROOTEDOPS_CASH_COMPLETION_KEY': CASH_KEY}):
            def reason(**change):
                self.cash_order(**change)
                return self.preview()['orders'][0]['reason']
            self.assertEqual(reason(cash_receipt_id=None), 'payment_evidence_required')
            self.assertEqual(reason(payment_digest=None), 'payment_evidence_required')
            self.assertEqual(reason(payment_mode='cash_due'), 'cash_due_policy_not_installed')
            self.assertEqual(reason(boxes=[]), 'delivery_or_package_receipts')
            self.cash_order()
            self.policies['cash']['exceptions'] = {'99': 'customer query'}
            self.assertEqual(self.preview()['orders'][0]['reason'], 'policy_exception')
            self.policies['cash'] = None
            self.assertEqual(self.preview()['orders'][0]['reason'], 'cash_policy_not_installed')

    def test_manifest_and_worker_command(self):
        for change in (dict(orders=[]), dict(orders=['1', '1']), dict(orders=[261]), dict(reference='REPLACE'),
                       dict(suppress_email='yes'), dict(extra=1)):
            with self.assertRaises(ValueError):
                history.read_manifest(dict(MANIFEST, **change))
        argv = runner.command('apply', Path('/private/manifest.json'), 'abc', root=Path('/srv/RootedOps'))
        self.assertIn('EnvironmentFile=/run/rootedops/commerce-notifications.env', argv)
        self.assertEqual(argv[-2:], ['--confirm', 'abc'])


if __name__ == '__main__':
    unittest.main()
