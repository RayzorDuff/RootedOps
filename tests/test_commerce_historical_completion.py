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
import completion_policy  # noqa: E402
import historical_completion as history  # noqa: E402
import shipment_notifications as notifications  # noqa: E402

MANIFEST = dict(version=1, orders=['99', '98'], suppress_email=True, reviewer='owner', reference='batch-1')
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
