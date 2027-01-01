import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
import shipment_notifications as sn

CUTOFF = '2024-01-01T00:00:00Z'
WHEN = '2024-02-01T00:00:00Z'
DIGEST = hashlib.sha256(b'synthetic|USD|1.00').hexdigest()


def sample():
    box = dict(shipment_id='A', fulfillment_method='pickup', preparation='ready',
               delivered_at=WHEN, delivery_evidence='synthetic', packaged_at=WHEN,
               box_contents=[dict(name='sample', quantity=1)], box_lines=[dict(line_id='11', quantity=1)])
    return dict(order_id='99', order_created_at=CUTOFF, payment_digest=DIGEST, payment_mode='paid',
                order_status='processing', order_lines=[dict(line_id='11', quantity=2)],
                order_items=[dict(name='sample', quantity=2)], boxes=[
                    box, dict(box, shipment_id='B', fulfillment_method='local_delivery', handoff_at=WHEN)])


def payload():
    proof = sn.build_order_completion_evidence(sample(), cutoff_iso=CUTOFF)
    return sn.build_fulfillment_event(sn.validate_milestone_evidence(
        proof, 'order_completed', cutoff_iso=CUTOFF), cutoff_iso=CUTOFF)


def clearance(event, sent, **changes):
    import completion_clearance as cc
    import os
    import time
    review = dict(order_id='99', number='99', merchant='MERCHANT001', payment_id='synthetic',
                  currency='USD', total='1.00', checked_at=int(time.time()), source='acquirer_dispute_manager',
                  reviewer='fixture', reference='case-log', dispute='clear', chargeback='clear',
                  evidence_sha256=event['evidence_sha256'], terminal_email_sent=sent)
    charge = dict(id='synthetic', status='succeeded', paid=True, amount=100, amount_captured=100,
                  currency='usd', external_reference_id='99', order='test')
    payment = dict(id='synthetic', amount=100, result='SUCCESS', offline=False,
                   externalReferenceId='99', order={'id':'test'}, cardTransaction={'type':'AUTH','state':'CLOSED'},
                   refunds={'elements':[]})
    payment.update(changes.pop('payment', {}))
    charge.update(changes.pop('charge', {}))
    review.update(changes)
    with patch.dict(os.environ, CLOVER_LIVE_MERCHANT_ID='MERCHANT001', ROOTEDOPS_COMPLETION_KEY='a'*64,
                    CLOVER_LIVE_PRIVATE_KEY='x'*40, CLOVER_LIVE_PLATFORM_TOKEN='y'*32), \
            patch.object(cc, 'get_charge', return_value=charge), patch.object(cc, 'get_payment', return_value=payment):
        return cc.authorize(event, review, 'https://dankmushrooms.net', sent)


class Clearance(unittest.TestCase):
    def test_provider_and_acquirer_vetoes(self):
        self.assertIn('mac', clearance(payload(), False))
        for case in [dict(checked_at=1), dict(checked_at=9999999999), dict(dispute='open'),
                     dict(chargeback='unknown'), dict(order_id='100'), dict(merchant='other'),
                     dict(payment_id='different'), dict(total='10.30'), dict(number='100'),
                     dict(charge={'amount_refunded':1}), dict(charge={'disputed':True}),
                     dict(payment={'refunds':None}), dict(payment={'chargeback':True}),
                     dict(payment={'refunds':{'elements':[{'amount':1}]}}), dict(payment={'voided':True})]:
            with self.subTest(case=case), self.assertRaises((ValueError, RuntimeError)):
                clearance(payload(), False, **case)


ZERO = hashlib.sha256(b'|USD|0.00').hexdigest()
POLICY = 'c5-synthetic-zero-balance'


def zero_payload():
    proof = sn.build_order_completion_evidence(dict(sample(), payment_digest=ZERO, payment_mode='zero_balance'),
                                               cutoff_iso=CUTOFF)
    return sn.build_fulfillment_event(sn.validate_milestone_evidence(
        proof, 'order_completed', cutoff_iso=CUTOFF), cutoff_iso=CUTOFF)


def zero_clearance(event, sent, policy=POLICY, origin='https://dankmushrooms.net', **changes):
    import completion_clearance as cc
    import time
    review = dict(order_id='99', number='99', policy=POLICY, total='0.00', currency='USD',
                  checked_at=int(time.time()), source='verified_zero_balance_receipt', reviewer='fixture',
                  reference='case-log', evidence_sha256=event['evidence_sha256'], terminal_email_sent=sent)
    review.update(changes)
    with patch.dict('os.environ', {'ROOTEDOPS_ZERO_BALANCE_KEY': 'b' * 64, 'ROOTEDOPS_COMPLETION_KEY': 'a' * 64}, clear=True), \
            patch.object(cc, 'get_charge', side_effect=AssertionError('No payment lookup')), \
            patch.object(cc, 'get_payment', side_effect=AssertionError('No payment lookup')):
        return cc.authorize_zero_balance(event, review, origin, sent, policy=policy)


class ZeroBalanceClearance(unittest.TestCase):
    def test_policy_review_and_total_are_required(self):
        claims = json.loads(zero_clearance(zero_payload(), False)['body'])
        self.assertEqual((claims['scope'], claims['policy']), ('zero-balance-v1', POLICY))
        self.assertNotIn('merchant', claims)
        self.assertNotIn('payment_id', json.dumps(claims))
        for case in [dict(policy=None), dict(policy='another-policy-1'), dict(checked_at=1), dict(total='1.00'),
                     dict(order_id='100'), dict(source='acquirer_dispute_manager'), dict(reviewer=' '),
                     dict(terminal_email_sent=True), dict(evidence_sha256='0' * 64), dict(payment_id='invented')]:
            with self.subTest(case=case), self.assertRaises(ValueError):
                zero_clearance(zero_payload(), False, **case)

    def test_a_paid_order_cannot_use_the_zero_balance_scope(self):
        with self.assertRaises(ValueError):
            zero_clearance(payload(), False)

    def test_clover_scope_still_refuses_a_zero_total(self):
        with self.assertRaises((ValueError, RuntimeError)):
            clearance(zero_payload(), False, total='0.00', payment_id='')


class Completion(unittest.TestCase):
    def test_exact_coverage_and_adverse_states(self):
        self.assertEqual(payload()['fulfillment_method'], 'mixed')
        for field, value in [('order_status', 'on-hold'), ('refunded', True), ('cancelled', True),
                             ('disputed', True), ('payment_digest', None), ('boxes', sample()['boxes'][:1])]:
            self.assertIsNone(sn.build_order_completion_evidence(dict(sample(), **{field:value}), cutoff_iso=CUTOFF))
        for change in [dict(delivered_at=None, handoff_at=WHEN), dict(preparation='draft'),
                       dict(box_lines=[dict(line_id='12', quantity=1)]), dict(delivery_evidence='')]:
            order = sample()
            order['boxes'][0].update(change)
            self.assertIsNone(sn.build_order_completion_evidence(order, cutoff_iso=CUTOFF))

    def test_carrier_custody_is_insufficient(self):
        order = sample()
        box = order['boxes'][0]
        box.update(fulfillment_method='shipping', carrier='USPS', postage_mode='production',
                   tracking_number='9400000000000000000000', print_state='confirmed', handoff_at=WHEN)
        self.assertTrue(sn.build_order_completion_evidence(order, cutoff_iso=CUTOFF))
        box.update(print_state='unqueued')
        self.assertIsNone(sn.build_order_completion_evidence(order, cutoff_iso=CUTOFF))
        for state, env in [('cancelled','production'), ('refunded','production'),
                           ('manual','tem'), ('purchased','manual_actual')]:
            self.assertIsNone(sn.postage_mode(state, env))
        box.update(postage_mode=sn.postage_mode('manual', 'manual_actual'))
        self.assertIsNone(sn.build_order_completion_evidence(order, cutoff_iso=CUTOFF))
        box.update(manual_receipt=True)
        self.assertTrue(sn.build_order_completion_evidence(order, cutoff_iso=CUTOFF))
        box.pop('delivered_at')
        self.assertIsNone(sn.build_order_completion_evidence(order, cutoff_iso=CUTOFF))

    def test_zero_balance_requires_verified_receipt(self):
        pg = Mock()
        digest = hashlib.sha256(b'|USD|0.00').hexdigest()
        for rows in [[], [(False,)], [(True,)]]:
            pg.execute.return_value.fetchall.return_value = rows
            self.assertEqual(sn.completion_payment(pg, 'test', '99',
                dict(total='0.00', currency='USD', payment_processor='no_payment_required'),
                dict(payment_digest=digest)), ('zero_balance', digest if rows == [(True,)] else None))

    def test_payment_match(self):
        pg = Mock()
        for rows in [[], [(False,)], [(True,), (True,)], [(True,)]]:
            pg.execute.return_value.fetchall.return_value = rows
            _, digest = sn.completion_payment(pg, 'test', '99',
                dict(total='1.00', currency='USD', processor_payment_id='synthetic', payment_processor='clover'),
                dict(payment_digest=DIGEST))
            self.assertEqual(digest, DIGEST if rows == [(True,)] else None)

    def test_lost_completion_response(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        deliver = Mock(side_effect=TimeoutError)
        completion = sn.build_order_completion_evidence(sample(), cutoff_iso=CUTOFF)
        result = sn.dispatch_notification(db, completion, 'order_completed', cutoff_iso=CUTOFF,
                                          deliver=deliver, enabled=True)
        self.assertEqual(result['status'], 'ambiguous_review_required')
        key, digest = db.execute('SELECT idempotency_key,evidence_sha256 FROM shipment_notifications').fetchone()
        remote = dict(order_status='completed', completion_state='verified', events={})
        def check(apply):
            return sn.reconcile_order_completions(db, [(sample(), remote)], cutoff_iso=CUTOFF,
                deliver=deliver, reconcile=None, apply=apply, clearance=clearance)[0]['action']
        self.assertEqual(check(True), 'missing_or_invalid_completion')
        remote['events'][key] = dict(status='recorded', milestone='order_completed', evidence_sha256='0'*64)
        self.assertEqual(check(True), 'completion_conflict')
        remote['events'][key]['evidence_sha256'] = digest
        self.assertEqual(check(False), 'repair_local_claim')
        self.assertEqual(check(True), 'local_claim_repaired')
        self.assertEqual(check(True), 'already_completed')
        deliver.assert_called_once()

    def test_completion_between_snapshot_and_reconciliation(self):
        initial = dict(order_status='processing', completion_state='pending', events={})
        for ref, stage in [('A', 'customer_collected'), ('B', 'local_delivery_completed')]:
            initial['events'][ref + ':' + stage] = dict(
                milestone=stage, status='recorded', shipment_id=ref, event_at=WHEN)
        key = payload()['event_key']
        _, reconcile = sn.woo_event_transport('https://dankmushrooms.net', 'Basic synthetic')
        for state, success in [('recorded', 'duplicate'), ('ambiguous', 'reconciled_delivered'),
                               ('sending', 'reconciled_delivered')]:
            for local, remote in [(DIGEST, DIGEST), (DIGEST, payload()['evidence_sha256']),
                                  (DIGEST, None), ('', ''), ('', DIGEST)]:
                with self.subTest(state=state, local=local, remote=remote):
                    db = sqlite3.connect(':memory:')
                    self.addCleanup(db.close)
                    sn.init_ledger(db)
                    db.execute("""INSERT INTO shipment_notifications VALUES
                        (?, '99', '99', 'order_completed', '', ?, ?, NULL, ?)""",
                        (key, local, state, WHEN))
                    receipt = dict(status='recorded', milestone='order_completed')
                    if remote is not None:
                        receipt['evidence_sha256'] = remote
                    latest = dict(order_status='completed', completion_state='verified', events={key: receipt})
                    deliver = Mock()
                    with patch.object(sn, '_woo_rootedops_request', return_value=latest) as request:
                        result = sn.reconcile_order_completions(db, [(sample(), initial)], cutoff_iso=CUTOFF,
                            deliver=deliver, reconcile=reconcile, apply=True, clearance=clearance)[0]
                    request.assert_called_once()
                    self.assertEqual(request.call_args.args[2], 'GET')
                    deliver.assert_not_called()
                    match = local == remote == DIGEST
                    self.assertEqual(result['result'], success if match else 'completion_conflict')
                    self.assertEqual(db.execute('SELECT state,evidence_sha256 FROM shipment_notifications').fetchone(),
                                     ('recorded' if match else state, local))

    def test_duplicate_completion_response_requires_readback(self):
        completion = sn.build_order_completion_evidence(sample(), cutoff_iso=CUTOFF)
        for digest in (None, DIGEST, payload()['evidence_sha256']):
            with self.subTest(digest=digest):
                db = sqlite3.connect(':memory:')
                self.addCleanup(db.close)
                deliver = Mock(return_value=dict(status='duplicate', order_status='completed'))
                reconcile = Mock(return_value=dict(found=True, status='recorded', evidence_sha256=digest))
                result = sn.dispatch_notification(db, completion, 'order_completed', cutoff_iso=CUTOFF,
                                                  deliver=deliver, reconcile=reconcile, enabled=True)
                deliver.assert_called_once()
                reconcile.assert_called_once()
                expected = 'duplicate' if digest == payload()['evidence_sha256'] else 'completion_conflict'
                self.assertEqual(result['status'], expected)

    def test_dry_run_and_recovery(self):
        db = sqlite3.connect(':memory:')
        deliver = Mock(return_value=dict(status='recorded', order_status='completed'))
        remote = dict(order_status='processing', events={})
        def run(apply):
            return sn.reconcile_order_completions(db, [(sample(), remote)], cutoff_iso=CUTOFF,
                                                  deliver=deliver, reconcile=None, apply=apply, clearance=clearance)[0]['action']
        self.assertEqual(run(True), 'review')
        for ref, stage in [('A', 'customer_collected'), ('B', 'local_delivery_completed')]:
            remote['events'][ref + ':' + stage] = dict(milestone=stage, status='recorded', shipment_id=ref, event_at=WHEN)
        self.assertEqual(run(False), 'complete_order')
        with self.assertRaises(sn.NotificationBlocked):
            sn.reconcile_order_completions(db, [(sample(), remote)], cutoff_iso=CUTOFF,
                                           deliver=deliver, reconcile=None, apply=True)
        self.assertEqual(db.total_changes, 0)
        deliver.assert_not_called()
        run(True)
        run(True)
        deliver.assert_called_once()
        self.assertEqual(deliver.call_args.args[1]['event_key'], 'order:99:order_completed')
        db.close()

    @unittest.skipUnless(shutil.which('php'), 'PHP CLI required')
    def test_plugin(self):
        subprocess.run(['php', '-n'], input=harness(), text=True, check=True)

    @unittest.skipUnless(shutil.which('php'), 'PHP CLI required')
    def test_plugin_zero_balance(self):
        subprocess.run(['php', '-n'], input=zero_harness(), text=True, check=True)
        result = subprocess.run(['php', '-n'], input=zero_harness(), text=True, check=True, capture_output=True,
                                env={**os.environ, 'EQUAL_KEYS': '1'})
        self.assertIn('Equal keys refused', result.stdout)
        subprocess.run(['php', '-n'], input=zero_harness(), text=True, check=True, env={**os.environ, 'SUPPRESS': '1'})


def harness():
    plugin = (ROOT / 'wordpress/dank-mu-plugins/rootedops-fulfillment.php').read_text()
    fixture = Path(__file__).with_suffix('.php').read_text()
    fixture = fixture.replace('SIGNED_FIXTURES', json.dumps([clearance(payload(), sent) for sent in (False, True)]))
    return fixture.replace('/* plugin */', plugin.removeprefix('<?php')).replace('PAYLOAD_JSON', json.dumps(payload(), sort_keys=True))


def zero_harness():
    plugin = (ROOT / 'wordpress/dank-mu-plugins/rootedops-fulfillment.php').read_text()
    fixture = Path(__file__).with_name('test_commerce_zero_balance_completion.php').read_text()
    fixture = fixture.replace('SIGNED_FIXTURE', json.dumps(zero_clearance(zero_payload(), False)))
    from completion_policy import site_check
    fixture = fixture.replace('SITE_CHECK', site_check(POLICY, 'b' * 64))
    return fixture.replace('/* plugin */', plugin.removeprefix('<?php')).replace(
        'PAYLOAD_JSON', json.dumps(zero_payload(), sort_keys=True))


if __name__ == '__main__':
    print(zero_harness() if sys.argv[1:] == ['zero'] else harness())
