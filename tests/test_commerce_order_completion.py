import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import Mock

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
                deliver=deliver, reconcile=None, apply=apply)[0]['action']
        self.assertEqual(check(True), 'missing_or_invalid_completion')
        remote['events'][key] = dict(status='recorded', milestone='order_completed', evidence_sha256='0'*64)
        self.assertEqual(check(True), 'completion_conflict')
        remote['events'][key]['evidence_sha256'] = digest
        self.assertEqual(check(False), 'repair_local_claim')
        self.assertEqual(check(True), 'local_claim_repaired')
        self.assertEqual(check(True), 'already_completed')
        deliver.assert_called_once()

    def test_dry_run_and_recovery(self):
        db = sqlite3.connect(':memory:')
        deliver = Mock(return_value=dict(status='recorded', order_status='completed'))
        remote = dict(order_status='processing', events={})
        def run(apply):
            return sn.reconcile_order_completions(db, [(sample(), remote)], cutoff_iso=CUTOFF,
                                                  deliver=deliver, reconcile=None, apply=apply)[0]['action']
        self.assertEqual(run(True), 'review')
        for ref, stage in [('A', 'customer_collected'), ('B', 'local_delivery_completed')]:
            remote['events'][ref + ':' + stage] = dict(milestone=stage, status='recorded', shipment_id=ref, event_at=WHEN)
        self.assertEqual(run(False), 'complete_order')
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


def harness():
    plugin = (ROOT / 'wordpress/dank-mu-plugins/rootedops-fulfillment.php').read_text()
    fixture = Path(__file__).with_suffix('.php').read_text()
    return fixture.replace('/* plugin */', plugin.removeprefix('<?php')).replace('PAYLOAD_JSON', json.dumps(payload()))


if __name__ == '__main__':
    print(harness())
