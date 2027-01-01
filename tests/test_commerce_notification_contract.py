"""Customer notification contract with synthetic orders (#255): what must never send, for every fulfillment method.

Complements test_commerce_shipment_notifications.py, which covers the normal sequences. No mail, network or real order.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations' / 'commerce'))
import shipment_notifications as sn  # noqa: E402

CUTOFF = '2026-12-14T00:00:00Z'
ITEMS = [dict(name='Synthetic kit', quantity=1)]
SEQUENCES = {
    'shipping': ['preparing', 'ready_for_pickup', 'carrier_handover', 'delivered'],
    'local_delivery': ['preparing', 'ready_for_local_delivery', 'local_delivery_started', 'local_delivery_completed'],
    'pickup': ['preparing', 'ready_for_customer_pickup', 'customer_collected'],
}
ADVERSE = (dict(cancelled=True), dict(refunded=True), dict(on_hold=True), dict(order_status='cancelled'),
           dict(order_status='refunded'), dict(order_status='on-hold'), dict(order_status='failed'))


class Store:
    """WooCommerce side: one durable entry per event key, like the real endpoint."""

    def __init__(self):
        self.events = {}
        self.emails = []

    def deliver(self, order_id, event):
        key = (order_id, event['event_key'])
        if key in self.events:
            return dict(status='duplicate', prior_status=self.events[key], event_key=key[1], email_id='x', email_sent=False)
        self.events[key] = 'sent' if event.get('send_email') else 'recorded'
        if event.get('send_email'):
            self.emails.append(event)
        return dict(status=self.events[key], event_key=key[1], email_id='x', email_sent=bool(event.get('send_email')))

    def reconcile(self, order_id, event_key):
        status = self.events.get((order_id, event_key))
        return dict(found=bool(status), status=status, email_id='x')


class NotificationContractTests(unittest.TestCase):
    def setUp(self):
        self.ledger = self.new_ledger()
        self.store = Store()
        self.now = datetime.now(timezone.utc) - timedelta(minutes=5)

    def new_ledger(self):
        ledger = sqlite3.connect(':memory:')
        self.addCleanup(ledger.close)
        return ledger

    def order(self, method, steps, **changes):
        """A synthetic order that reached this many steps of its method's sequence."""
        now = self.now.isoformat()
        box = dict(shipment_id='BOX-1', fulfillment_method=method, box_contents=ITEMS, partial_shipment=False, print_state='unqueued')
        if method == 'shipping':
            box.update(carrier='USPS', service='USPS Ground Advantage', tracking_number='9400111899223456789012',
                       postage_mode='production', dropoff_planned=True, pickup_recorded_at=now)
        if steps >= 2:
            box.update(preparation='ready', packaged_at=now, print_state='confirmed', print_confirmed_at=now)
        if steps >= 3:
            box['handoff_at'] = now
        if steps >= len(SEQUENCES[method]):
            box.update(delivered_at=now, delivery_evidence='Synthetic evidence')
        order = dict(order_id='9001', order_created_at='2026-12-14T10:00:00Z', order_status='processing', payment_mode='paid',
                     order_items=ITEMS, fulfillment_method=method, all_units_boxed=True, boxes=[box] if steps >= 2 else [],
                     first_assigned_unit_code='UNIT-1', first_assigned_at=now, assigned_contents=ITEMS)
        order.update(changes)
        return order

    def sync(self, order):
        before = len(self.store.emails)
        try:
            sn.sync_order_notifications(self.ledger, order, cutoff_iso=CUTOFF, deliver=self.store.deliver,
                                        reconcile=self.store.reconcile, enabled=True, send_delivered_email=True,
                                        send_collected_email=True, max_age_hours=24)
        except sn.NotificationBlocked:
            pass
        return [event['milestone'] for event in self.store.emails[before:]]

    def test_cancelled_refunded_or_held_order_sends_nothing_at_any_step(self):
        for method, sequence in SEQUENCES.items():
            for steps in range(1, len(sequence) + 1):
                for adverse in ADVERSE:
                    with self.subTest(method=method, steps=steps, adverse=adverse):
                        self.setUp()
                        self.assertEqual(self.sync(self.order(method, steps, **adverse)), [])
                        self.assertEqual(self.store.events, {})

    def test_cancellation_between_steps_stops_the_sequence(self):
        for method, sequence in SEQUENCES.items():
            with self.subTest(method):
                self.setUp()
                self.assertEqual(self.sync(self.order(method, 1)), sequence[:1])
                for steps in range(2, len(sequence) + 1):
                    self.assertEqual(self.sync(self.order(method, steps, order_status='cancelled', cancelled=True)), [])

    def test_reprinted_label_is_not_announced_again(self):
        order = self.order('shipping', 2)
        self.assertEqual(self.sync(order)[-1:], ['ready_for_pickup'])
        order['boxes'][0]['print_confirmed_at'] = (self.now + timedelta(minutes=3)).isoformat()
        self.assertEqual(self.sync(order), [])
        order['boxes'][0]['print_state'] = 'queued'
        self.assertEqual(self.sync(order), [], 'a label that is being printed again')

    def test_lost_or_restored_ledger_does_not_send_again(self):
        for method, sequence in SEQUENCES.items():
            with self.subTest(method):
                self.setUp()
                for steps in range(1, len(sequence) + 1):
                    self.assertEqual(self.sync(self.order(method, steps)), [sequence[steps - 1]])
                    # An older backup of the worker's ledger knows nothing of this step; WooCommerce does.
                    self.ledger = self.new_ledger()
                    self.assertEqual(self.sync(self.order(method, steps)), [])

    def test_event_carries_no_customer_identity(self):
        private = dict(billing_email='buyer@example.test', billing_phone='555-0100', shipping_address='100 Synthetic Street',
                       customer_note='Private note')
        for method, sequence in SEQUENCES.items():
            self.setUp()
            order = self.order(method, len(sequence), **private)
            order['boxes'][0].update(private)
            self.sync(order)
            self.assertTrue(self.store.emails)
            for event in self.store.emails:
                for value in private.values():
                    self.assertNotIn(value, repr(event), (method, event['milestone']))


if __name__ == '__main__':
    unittest.main()
