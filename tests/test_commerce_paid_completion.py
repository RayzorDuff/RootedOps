"""Standing completion of paid orders: synthetic evidence only, no Clover or Woo access."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'integrations/commerce'), str(ROOT / 'scripts'), str(Path(__file__).parent)]
import completion_clearance  # noqa: E402
import completion_policy  # noqa: E402
import paid_completion  # noqa: E402
import shipment_notifications as notifications  # noqa: E402
import commerce_order_worker_env  # noqa: E402

KEY, OTHER = 'c' * 64, 'a' * 64
POLICY = dict(enabled=True, version=1, policy_id='paid-orders-2027', reviewer='reviewer', review_reference='ref',
              valid_from='2024-01-01T00:00:00Z', valid_through='2024-12-31T00:00:00Z')
CUTOFF = '2023-01-01T00:00:00Z'
NOW = datetime(2024, 6, 1, tzinfo=timezone.utc)
DIGEST = hashlib.sha256(b'synthetic-txn|USD|10.00').hexdigest()


def snapshot():
    when = '2024-03-01T00:00:00+00:00'
    return dict(order_id='99', order_created_at=when, order_status='processing', payment_mode='paid',
                payment_digest=DIGEST, processor_payment_id='synthetic-txn', total='10.00',
                order_lines=[dict(line_id='11', quantity=1)],
                boxes=[dict(shipment_id='A', fulfillment_method='pickup', preparation='ready', packaged_at=when,
                            box_contents=['synthetic'],
                            delivered_at=when, delivery_evidence='collected', box_lines=[dict(line_id='11', quantity=1)])])


def woo(policy):
    box = notifications.build_order_completion_evidence(snapshot(), cutoff_iso=CUTOFF)['completed_shipments'][0]
    key = notifications.event_idempotency_key(dict(box, milestone='customer_collected', **box['tracking']))
    receipt = dict(shipment_id='A', milestone='customer_collected', status='sent', event_at=box['completed_at'])
    return dict(order_status='processing', completion_state='pending', order_number='99',
                paid_completion_check=completion_policy.site_check(policy['policy_id'], KEY, 'standing-clover-v1'),
                events={key: receipt})


class PaidCompletionTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {'ROOTEDOPS_PAID_COMPLETION_KEY': KEY, 'CLOVER_LIVE_MERCHANT_ID': 'MERCHANT'})
        env.start()
        self.addCleanup(env.stop)
        self.policy = completion_policy.load_paid(dict(paid_completion=POLICY))
        self.db = sqlite3.connect(':memory:')
        notifications.init_ledger(self.db)
        self.delivered, self.checks = [], []

    def authorize(self, event, number, payment_id, total, origin, sent, *, policy):
        self.checks.append((payment_id, total, sent))
        return dict(body='synthetic', mac='synthetic')

    def run_one(self, snap=None, remote=None, authorize=None, deliver=None):
        def record(order_id, payload):
            self.delivered.append(payload)
            return dict(status='recorded', event_key=payload['event_key'], order_status='completed',
                        order_completed=True, woo_completed_email_suppressed=True)
        return paid_completion.complete(
            self.db, snap or snapshot(), remote or woo(self.policy), policy=self.policy,
            origin='https://dankmushrooms.net', cutoff_iso=CUTOFF, deliver=deliver or record,
            reconcile=None, now=NOW, authorize=authorize or self.authorize)

    def test_completes_once_and_a_repeat_sends_nothing(self):
        self.assertEqual(self.run_one()['completion'], 'completed')
        self.assertEqual(self.checks, [('synthetic-txn', '10.00', True)])
        self.assertEqual(len(self.delivered), 1)
        self.assertNotEqual(self.run_one().get('reason'), 'payment_review')
        self.assertEqual(len(self.delivered), 1)

    def test_exceptions_missing_evidence_and_adverse_payment_stay_with_the_operator(self):
        self.policy['exceptions'] = {'99': 'dispute received'}
        self.assertEqual(self.run_one()['reason'], 'policy_exception')
        self.policy['exceptions'] = {}
        self.assertEqual(self.run_one(snap=dict(snapshot(), payment_digest=None))['reason'], 'payment_evidence_required')
        partial = snapshot()
        partial['order_lines'] = [dict(line_id='11', quantity=2)]
        self.assertEqual(self.run_one(snap=partial)['reason'], 'delivery_or_package_receipts')
        self.assertEqual(self.run_one(remote=dict(woo(self.policy), paid_completion_check=None))['reason'],
                         'woo_policy_not_ready')

        def refuse(*args, **kwargs):
            raise ValueError('Adverse payment signal')

        def unavailable(*args, **kwargs):
            raise RuntimeError('lookup failed')
        self.assertEqual(self.run_one(authorize=refuse)['reason'], 'payment_review')
        self.assertEqual(self.run_one(authorize=unavailable)['reason'], 'clover_unavailable')
        self.assertEqual(self.delivered, [])

    def test_clearance_is_bound_to_the_payment_and_needs_its_own_key(self):
        event = dict(order_id='99', payment_digest=DIGEST)
        args = (event, '99', 'synthetic-txn', '10.00', 'https://dankmushrooms.net', False)
        with patch.object(completion_clearance, '_current_payment') as read:
            signed = completion_clearance.authorize_paid_policy(*args, policy=self.policy)
            read.assert_called_once_with(event, '99', 'synthetic-txn', '10.00')
        self.assertEqual(signed['mac'], hmac.new(KEY.encode(), signed['body'].encode(), 'sha256').hexdigest())
        self.assertEqual(json.loads(signed['body'])['scope'], 'standing-clover-v1')
        with self.assertRaisesRegex(ValueError, 'evidence required'):
            completion_clearance.authorize_paid_policy(event, '99', 'synthetic-txn', '0.00', args[4], False,
                                                       policy=self.policy)
        with patch.dict(os.environ, {'ROOTEDOPS_ZERO_BALANCE_KEY': KEY}), self.assertRaisesRegex(ValueError, 'separate'):
            completion_clearance.paid_key()

    def test_policy_is_off_by_default_and_respects_its_window(self):
        self.assertIsNone(completion_policy.load_paid({}))
        self.assertIsNone(completion_policy.load_paid(dict(paid_completion=dict(POLICY, enabled=False))))
        for change in (dict(valid_through='2023-01-01T00:00:00Z'), dict(reviewer='REPLACE'),
                       dict(treatments=['owner_distribution'])):
            with self.assertRaises(ValueError):
                completion_policy.load_paid(dict(paid_completion=dict(POLICY, **change)))

    def test_clover_credentials_are_projected_only_with_the_paid_key(self):
        base = ('COMMERCE_LIVE_MP_DSN=postgresql://u@h/d\nCOMMERCE_WOO_FULFILLMENT_AUTHORIZATION=Basic x\n'
                'CLOVER_LIVE_MERCHANT_ID=m\nCLOVER_LIVE_PRIVATE_KEY=k\nCLOVER_LIVE_PLATFORM_TOKEN=t\n')
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp) / '.env', Path(tmp) / 'out'
            for extra, expected in (('', False), (f'DANK_MP_PAID_COMPLETION_KEY={KEY}\n', True)):
                source.write_text(base + extra)
                source.chmod(0o600)
                commerce_order_worker_env.project(source, target, 'notifications')
                self.assertEqual('CLOVER_LIVE_PRIVATE_KEY=' in target.read_text(), expected)

    def test_worker_uses_the_policy_only_after_activation(self):
        """The sync command hands paid orders to the policy, and never sends an uncleared completion."""
        snap = snapshot()
        remote = woo(self.policy)
        config = dict(enabled=True, complete_orders=True, completion_start_iso=CUTOFF, cutoff_iso=CUTOFF,
                      site_key='danks.store', woo_origin='https://dankmushrooms.net', paid_completion=POLICY)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'commerce-notifications.json'
            path.write_text(json.dumps(config))
            path.chmod(0o600)
            for activation, expected in (([], 0), (['--authorization', str(path)], 1)):
                argv = ['worker', 'sync', '--config', str(path), '--ledger', str(Path(tmp) / 'ledger.db'), *activation]
                pg = MagicMock()
                with patch.object(sys, 'argv', argv), patch.dict(sys.modules, psycopg=pg), \
                        patch.dict(os.environ, WOO_AUTHORIZATION='x', COMMERCE_LIVE_MP_DSN='x'), \
                        patch('runtime_authorization.require'), \
                        patch.object(notifications, '_audit_connection'), \
                        patch.object(notifications, 'woo_event_transport', return_value=(None, None)), \
                        patch.object(notifications, '_load_order_snapshots', return_value=[(snap, remote)]), \
                        patch.object(notifications, 'sync_order_notifications', return_value=[]) as sync, \
                        patch.object(paid_completion, 'complete', return_value=dict(order_id='99')) as paid, \
                        redirect_stdout(io.StringIO()):
                    notifications._main()
                self.assertFalse(sync.call_args.kwargs['complete_orders'])
                # Stale steps are still recorded without email while the paid policy owns completion.
                self.assertEqual(sync.call_args.kwargs['max_age_hours'], 24)
                self.assertEqual(paid.call_count, expected)

    @unittest.skipUnless(shutil.which('php'), 'PHP CLI required')
    def test_woo_accepts_only_the_matching_policy_key_and_order(self):
        event = dict(order_id='99', payment_digest=DIGEST)

        def clearance(**change):
            claims = dict(dict(scope='standing-clover-v1', policy=POLICY['policy_id'], merchant='MERCHANT',
                               origin='https://dankmushrooms.net', number='99', checked_at=None,
                               terminal_email_sent=False, event=event), **change)
            return claims

        plugin = (ROOT / 'wordpress/dank-mu-plugins/rootedops-fulfillment.php').read_text().removeprefix('<?php')
        script = """<?php
define('ABSPATH', '/unused/'); function add_action() {} function add_filter() {}
define('ROOTEDOPS_COMPLETION_KEY', str_repeat('a', 64));
define('ROOTEDOPS_PAID_COMPLETION_KEY', getenv('PAID_KEY'));
define('ROOTEDOPS_PAID_COMPLETION_POLICY', 'paid-orders-2027');
define('ROOTEDOPS_CLOVER_MERCHANT', 'MERCHANT');
function home_url() { return 'https://dankmushrooms.net'; }
class WC_Order { public $total = 10; public $meta = [];
  function get_order_number() { return '99'; } function get_currency() { return 'USD'; }
  function get_total() { return $this->total; } function get_payment_method() { return 'clover_payments'; }
  function get_transaction_id() { return 'synthetic-txn'; } function get_meta($k) { return $this->meta[$k] ?? ''; } }
""" + plugin + """
$case = json_decode(getenv('CASE'), true);
$claims = $case['claims']; $claims['checked_at'] = time();
$body = json_encode($claims);
$event = $claims['event'] + ['clearance' => ['body' => $body, 'mac' => hash_hmac('sha256', $body, $case['key'])]];
$order = new WC_Order(); $order->total = $case['total']; $order->meta = $case['meta'];
echo rootedops_mp_reviewed_clearance(false, $order, $event, false) ? 'allowed' : 'refused';
"""

        def verdict(paid_key=KEY, key=KEY, total=10, meta=None, **change):
            case = dict(claims=clearance(**change), key=key, total=total, meta=meta or {})
            return subprocess.run(['php', '-n'], input=script, text=True, capture_output=True, check=True,
                                  env=dict(os.environ, PAID_KEY=paid_key, CASE=json.dumps(case))).stdout

        self.assertEqual(verdict(), 'allowed')
        for change in (dict(policy='paid-orders-2028'), dict(merchant='OTHER'), dict(key=OTHER), dict(total=0),
                       dict(meta={'_rootedops_disputed': '1'}), dict(paid_key=OTHER, key=OTHER),
                       dict(scope='zero-balance-v1')):
            self.assertEqual(verdict(**change), 'refused', change)


RECEIPT = '4f0c27a1-6d1c-4a53-9a57-0f6f6f2c9a11'


class CashCompletionTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {'ROOTEDOPS_CASH_COMPLETION_KEY': KEY})
        env.start()
        self.addCleanup(env.stop)
        self.policy = completion_policy.load_cash(dict(cash_completion=dict(POLICY, policy_id='cash-orders-2027')))
        self.db = sqlite3.connect(':memory:')
        self.delivered = []
        self.digest = completion_clearance.cash_digest(RECEIPT, '10.00')
        self.snap = dict(snapshot(), payment_mode='cash', payment_digest=self.digest, processor_payment_id=None,
                         cash_receipt_id=RECEIPT)

    def run_one(self, **change):
        def record(order_id, payload):
            self.delivered.append(payload)
            return dict(status='recorded', event_key=payload['event_key'], order_status='completed')
        remote = woo(self.policy)
        remote.pop('paid_completion_check')
        remote['cash_completion_check'] = completion_policy.site_check('cash-orders-2027', KEY, 'standing-cash-v1')
        return paid_completion.complete_cash(self.db, dict(self.snap, **change), remote, policy=self.policy,
                                             origin='https://dankmushrooms.net', cutoff_iso=CUTOFF, deliver=record,
                                             reconcile=None, now=NOW)

    def test_recorded_cash_completes_and_names_no_processor(self):
        self.assertEqual(self.run_one()['completion'], 'completed')
        claims = json.loads(self.delivered[0]['clearance']['body'])
        self.assertEqual((claims['scope'], claims['receipt_id']), ('standing-cash-v1', RECEIPT))
        self.assertNotIn('merchant', claims)

    def test_unpaid_or_mismatched_cash_is_never_completed(self):
        for change in (dict(payment_mode='cash_due', payment_digest=None, cash_receipt_id=None),
                       dict(payment_digest=None), dict(payment_digest=hashlib.sha256(b'|USD|10.00').hexdigest())):
            self.assertNotEqual(self.run_one(**change)['completion'], 'completed')
        due = dict(self.snap, payment_mode='cash_due')
        self.assertIsNone(notifications.build_order_completion_evidence(due, cutoff_iso=CUTOFF))
        self.assertEqual(self.delivered, [])

    def test_mode_comes_from_the_posted_receipt_and_not_from_the_woo_status(self):
        order = dict(total='10.00', currency='USD', payment_processor='cash')

        def mode(rows, digest):
            pg = MagicMock()
            pg.execute.return_value.fetchall.return_value = rows
            return notifications.cash_payment(pg, 'danks.store', '99', order, dict(payment_digest=digest))
        self.assertEqual(mode([], self.digest), ('cash_due', None, None))
        self.assertEqual(mode([(RECEIPT, True)], self.digest), ('cash', self.digest, RECEIPT))
        self.assertEqual(mode([(RECEIPT, True)], DIGEST)[1], None)
        self.assertEqual(mode([(RECEIPT, False)], self.digest)[1], None)

    def test_key_is_separate_from_every_other_scope(self):
        base = 'COMMERCE_LIVE_MP_DSN=postgresql://u@h/d\nCOMMERCE_WOO_FULFILLMENT_AUTHORIZATION=Basic x\n'
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp) / '.env', Path(tmp) / 'out'
            source.write_text(base + f'DANK_MP_CASH_COMPLETION_KEY={KEY}\n')
            source.chmod(0o600)
            commerce_order_worker_env.project(source, target, 'notifications')
            self.assertIn('ROOTEDOPS_CASH_COMPLETION_KEY=', target.read_text())
            source.write_text(base + f'DANK_MP_CASH_COMPLETION_KEY={KEY}\nDANK_MP_ZERO_BALANCE_KEY={KEY}\n')
            with self.assertRaisesRegex(ValueError, 'its own'):
                commerce_order_worker_env.project(source, target, 'notifications')
        for other in ('ROOTEDOPS_COMPLETION_KEY', 'ROOTEDOPS_PAID_COMPLETION_KEY', 'ROOTEDOPS_ZERO_BALANCE_KEY'):
            with patch.dict(os.environ, {other: KEY}), self.assertRaisesRegex(ValueError, 'separate'):
                completion_clearance.cash_key()


if __name__ == '__main__':
    unittest.main()
