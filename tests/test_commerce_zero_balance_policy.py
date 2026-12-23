"""Automatic completion of orders without payment: policy, evidence, refusals, replies and replay."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
sys.path.insert(0, str(ROOT / 'tests'))
import completion_policy
import runtime_authorization
import shipment_notifications as sn
import zero_balance_completion as zb
from test_commerce_order_completion import CUTOFF, WHEN, ZERO, sample

KEY, NOW = 'b' * 64, datetime(2024, 3, 1, tzinfo=timezone.utc)
BLOCK = dict(enabled=True, version=1, policy_id='synthetic-policy-v1', treatments=['owner_distribution'],
             reviewer='Synthetic reviewer', review_reference='synthetic-review',
             valid_from='2023-12-01T00:00:00Z', valid_through='2024-06-01T00:00:00Z')
POLICY = completion_policy.load({'zero_balance_completion': BLOCK})
ORDER = dict(sample(), payment_digest=ZERO, payment_mode='zero_balance')
ORIGIN = 'https://dankmushrooms.net'


class FakeRecords:
    """MushroomProcess 103 behaviour that matters to the worker."""

    def __init__(self, ready=True, reason=None, treatment='owner_distribution'):
        self.ready, self.reason, self.treatment, self.row, self.audit = ready, reason, treatment, {}, []

    def evidence(self, order_id):
        return dict(ready=self.ready, reason=self.reason, evidence=dict(treatment=self.treatment))

    def current(self, order_id):
        return dict(self.row)

    def save(self, order_id, state, *, reason=None, policy=None, evidence_sha256=None, **_):
        if self.row.get('state') == 'completed':
            raise RuntimeError('Order completion is already recorded')
        if state == 'authorized' and not self.ready:
            raise RuntimeError('Completion evidence is not complete')
        if state == 'completed' and self.row.get('evidence_sha256') != evidence_sha256:
            raise RuntimeError('Completion was not authorized with this evidence')
        row = dict(state=state, reason=reason, evidence_sha256=evidence_sha256, policy_sha256=policy['sha256'])
        if row != self.row:
            self.audit.append((state, reason))
        self.row = row


def remote(**changes):
    events = {f'{ref}:{stage}': dict(milestone=stage, status='recorded', shipment_id=ref, event_at=WHEN)
              for ref, stage in (('A', 'customer_collected'), ('B', 'local_delivery_completed'))}
    return dict(dict(order_status='processing', completion_state='pending', order_number='99', events=events,
                     zero_balance_check=completion_policy.site_check(POLICY['policy_id'], KEY)), **changes)


class Policy(unittest.TestCase):
    def test_absent_or_disabled_is_off(self):
        self.assertIsNone(completion_policy.load({}))
        self.assertIsNone(completion_policy.load({'zero_balance_completion': {'enabled': False}}))

    def test_incomplete_or_unbounded_policies_are_refused(self):
        for change in [dict(version=2), dict(policy_id='Short'), dict(treatments=[]), dict(treatments=['gift']),
                       dict(reviewer=' '), dict(review_reference='REPLACE_ME'), dict(valid_through='2030-01-01T00:00:00Z'),
                       dict(valid_from='2024-01-01'), dict(enabled='true'), dict(extra=1),
                       dict(exceptions={'0': 'x'}), dict(exceptions={'12': ''})]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                completion_policy.load({'zero_balance_completion': dict(BLOCK, **change)})
        for field in BLOCK:
            with self.subTest(missing=field), self.assertRaises(ValueError):
                completion_policy.load({'zero_balance_completion': {k: v for k, v in BLOCK.items() if k != field}})

    def test_activation_is_bound_to_the_reviewed_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            config, marker = Path(tmp) / 'c.json', Path(tmp) / 'authorized'
            config.write_text('{}')
            with self.assertRaises(SystemExit):
                runtime_authorization.require(marker, config, ('notifications',))
            marker.write_text('notifications:' + hashlib.sha256(b'{}').hexdigest() + '\n')
            runtime_authorization.require(marker, config, ('notifications',))
            with self.assertRaises(SystemExit):
                runtime_authorization.require(marker, config, ('admission', 'gift-admission'))
            config.write_text('{"enabled": true}')
            with self.assertRaises(SystemExit):
                runtime_authorization.require(marker, config, ('notifications',))


class Completion(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        sn.init_ledger(self.db)
        self.records = FakeRecords()
        self.deliver = Mock(return_value=dict(status='recorded', order_status='completed'))
        env = patch.dict('os.environ', {'ROOTEDOPS_ZERO_BALANCE_KEY': KEY}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def run_once(self, woo=None, order=ORDER, policy=POLICY, now=NOW, reconcile=None):
        return zb.complete(self.db, self.records, order, woo or remote(), policy=policy, origin=ORIGIN,
                           cutoff_iso=CUTOFF, deliver=self.deliver, reconcile=reconcile, now=now)

    def completed_remote(self):
        digest = self.db.execute('SELECT evidence_sha256 FROM shipment_notifications').fetchone()[0]
        done = remote(order_status='completed', completion_state='verified')
        done['events']['order:99:order_completed'] = dict(status='recorded', milestone='order_completed', evidence_sha256=digest)
        return done

    def test_completes_once_with_a_policy_clearance(self):
        self.assertEqual(self.run_once()['completion'], 'completed')
        self.assertEqual(self.records.audit, [('authorized', None), ('completed', None)])
        claims = json.loads(self.deliver.call_args.args[1]['clearance']['body'])
        self.assertEqual((claims['scope'], claims['basis'], claims['policy_sha256']),
                         ('zero-balance-v1', 'standing_policy', POLICY['sha256']))
        self.assertFalse({'merchant', 'payment_id', 'reviewer'} & set(claims))
        done = self.completed_remote()
        for _ in range(3):
            self.assertEqual(self.run_once(done)['completion'], 'completed')
        self.deliver.assert_called_once()
        self.assertEqual(len(self.records.audit), 2)

    def test_each_missing_requirement_waits_without_a_request(self):
        incomplete = deepcopy(ORDER)
        incomplete['boxes'] = incomplete['boxes'][:1]
        no_receipt = remote()
        del no_receipt['events']['A:customer_collected']
        cases = [
            ('erp_financial_evidence', dict(records=FakeRecords(False, 'erp_financial_evidence'))),
            ('policy_treatment', dict(records=FakeRecords(treatment='promotional_expense'))),
            ('policy_not_current', dict(now=NOW + timedelta(days=200))),
            ('policy_order_predates', dict(order=dict(ORDER, order_created_at='2023-11-01T00:00:00Z'))),
            ('policy_exception', dict(policy=completion_policy.load(
                {'zero_balance_completion': dict(BLOCK, exceptions={'99': 'Held for review'})}))),
            ('woo_package_receipts', dict(order=incomplete)), ('woo_package_receipts', dict(woo=no_receipt)),
            ('woo_policy_not_ready', dict(woo=remote(zero_balance_check=None))),
        ]
        for reason, options in cases:
            with self.subTest(reason=reason):
                self.records = options.pop('records', FakeRecords())
                self.assertEqual(self.run_once(**options), dict(order_id='99', completion='waiting', reason=reason))
                self.run_once(**options)
                self.assertEqual(self.records.audit, [('waiting', reason)])
        self.deliver.assert_not_called()

    def test_a_paid_total_can_never_be_signed(self):
        from completion_clearance import authorize_zero_balance_policy, zero_balance_key
        paid = sn.ready_completion(sample(), remote(), CUTOFF)[0]
        with self.assertRaises(ValueError):
            authorize_zero_balance_policy(paid, '99', ORIGIN, False, policy=POLICY)
        with patch.dict('os.environ', {'ROOTEDOPS_COMPLETION_KEY': KEY}), self.assertRaises(ValueError):
            zero_balance_key()
        with patch.dict('os.environ', {'ROOTEDOPS_ZERO_BALANCE_KEY': ''}), self.assertRaises(ValueError):
            self.run_once()
        self.deliver.assert_not_called()

    def test_lost_reply_is_settled_from_the_woo_receipt(self):
        self.deliver.side_effect = TimeoutError
        self.assertEqual(self.run_once()['reason'], 'woo_response_uncertain')
        self.assertEqual(self.run_once(self.completed_remote())['completion'], 'completed')
        self.deliver.assert_called_once()
        self.assertEqual(self.records.audit[-1], ('completed', None))

    def test_unavailable_woo_is_retried_without_more_audit_rows(self):
        self.deliver.side_effect = RuntimeError('HTTP 503')
        for _ in range(3):
            self.assertEqual(self.run_once()['completion'], 'retry')
        self.assertEqual(self.records.audit, [('authorized', None)])
        self.deliver.side_effect = None
        self.assertEqual(self.run_once()['completion'], 'completed')

    def test_refusal_is_held_until_evidence_or_policy_changes(self):
        self.deliver.side_effect = sn.WooConflict('Fresh order-specific clearance required')
        self.assertEqual(self.run_once()['reason'], 'woo_refused')
        self.assertEqual(self.run_once()['reason'], 'woo_refused')
        self.deliver.assert_called_once()
        self.deliver.side_effect = None
        renewed = completion_policy.load({'zero_balance_completion': dict(BLOCK, policy_id=POLICY['policy_id'],
                                                                          review_reference='second-review')})
        self.assertEqual(self.run_once(policy=renewed)['completion'], 'completed')

    def test_unexpected_woo_state_needs_review(self):
        self.assertEqual(self.run_once(remote(completion_state='partial_completion'))['reason'], 'woo_partial_completion')
        # Completed by hand in WooCommerce, without a verified receipt.
        outcome = self.run_once(remote(order_status='completed', completion_state='missing_or_invalid_completion'))
        self.assertEqual((outcome['completion'], outcome['reason']), ('review', 'missing_or_invalid_completion'))
        self.deliver.assert_not_called()

    def test_reopened_order_is_not_completed_twice(self):
        self.run_once()
        self.assertEqual(self.run_once()['reason'], 'woo_status_changed_after_completion')
        self.deliver.assert_called_once()

    def test_generic_completion_flag_ignores_zero_balance(self):
        sent = []
        deliver = lambda _order, event: sent.append(event['milestone']) or dict(status='recorded', order_status='processing')
        sn.sync_order_notifications(self.db, ORDER, cutoff_iso=CUTOFF, deliver=deliver, enabled=True, complete_orders=True)
        self.assertNotIn('order_completed', sent)


if __name__ == '__main__':
    unittest.main()
