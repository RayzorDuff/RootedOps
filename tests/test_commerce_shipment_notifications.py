from pathlib import Path
import sqlite3
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations' / 'commerce'))
import shipment_notifications as sn  # noqa: E402


class ShipmentNotificationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.sent = []
        self.cutoff = '2026-12-14T00:00:00Z'
        self.shipment = dict(
            shipment_id='BOX-1001',
            order_id='9001',
            carrier='USPS',
            service='USPS Ground Advantage',
            tracking_number='9400111899223456789012',
            postage_mode='production',
            print_state='confirmed',
            print_confirmed_at='2026-12-14T15:00:00Z',
            handoff_at=None,
            billing_email='customer@example.invalid',
            partial_shipment=True,
            box_contents=[dict(name="Lion's Mane Grow Kit", quantity=1)],
        )

    def sink(self, message):
        self.sent.append(message)
        return f'sink-{len(self.sent)}'

    def test_disabled_by_default_and_blocks_premature_handover(self):
        with self.assertRaisesRegex(sn.NotificationBlocked, 'disabled'):
            sn.dispatch_notification(self.db, self.shipment, 'ready_for_pickup',
                                     cutoff_iso=self.cutoff, sender=self.sink, enabled=False)
        with self.assertRaisesRegex(sn.NotificationBlocked, 'Missing persisted timestamp'):
            sn.dispatch_notification(self.db, self.shipment, 'carrier_handover',
                                     cutoff_iso=self.cutoff, sender=self.sink, enabled=True)
        self.assertEqual(self.sent, [])

    def test_two_distinct_milestones_idempotency_and_partial_contents(self):
        r1 = sn.dispatch_notification(self.db, self.shipment, 'ready_for_pickup',
                                      cutoff_iso=self.cutoff, sender=self.sink, enabled=True)
        self.assertEqual(r1['status'], 'sent')
        self.assertIn('may not update until USPS scans', self.sent[0]['body'])
        self.assertIn('Part of your order', self.sent[0]['body'])
        # Duplicate refresh/reprint does not send a second email.
        r1_dup = sn.dispatch_notification(self.db, self.shipment, 'ready_for_pickup',
                                          cutoff_iso=self.cutoff, sender=self.sink, enabled=True)
        self.assertEqual(r1_dup['status'], 'duplicate')
        self.assertEqual(len(self.sent), 1)
        # Actual carrier handover sends the second distinct milestone.
        handed = dict(self.shipment, handoff_at='2026-12-14T18:30:00Z')
        r2 = sn.dispatch_notification(self.db, handed, 'carrier_handover',
                                      cutoff_iso=self.cutoff, sender=self.sink, enabled=True)
        self.assertEqual(r2['status'], 'sent')
        self.assertIn('confirmed in USPS', self.sent[1]['body'])
        self.assertEqual(len(self.sent), 2)

    def test_ambiguous_delivery_and_historical_cutoff_protection(self):
        def timeout_sink(_msg):
            raise TimeoutError('smtp timeout')

        res = sn.dispatch_notification(self.db, self.shipment, 'ready_for_pickup',
                                       cutoff_iso=self.cutoff, sender=timeout_sink, enabled=True)
        self.assertEqual(res['status'], 'ambiguous_review_required')
        # Subsequent retry must NOT auto-resend while ambiguous.
        res2 = sn.dispatch_notification(self.db, self.shipment, 'ready_for_pickup',
                                        cutoff_iso=self.cutoff, sender=self.sink, enabled=True)
        self.assertEqual(res2['status'], 'ambiguous_review_required')
        self.assertEqual(self.sent, [])
        # Historical shipment before cutoff is blocked.
        old = dict(self.shipment, shipment_id='BOX-OLD', print_confirmed_at='2026-12-10T10:00:00Z')
        with self.assertRaisesRegex(sn.NotificationBlocked, 'Historical shipment'):
            sn.dispatch_notification(self.db, old, 'ready_for_pickup',
                                     cutoff_iso=self.cutoff, sender=self.sink, enabled=True)


if __name__ == '__main__':
    unittest.main()
