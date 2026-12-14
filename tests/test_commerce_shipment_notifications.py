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
        self.woo_updates = []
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

    def woo_sink(self, order_id, payload):
        self.woo_updates.append((order_id, payload))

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

    def test_full_six_milestone_lifecycle_and_partial_completion_guard(self):
        # 1. Order received reuses native Woo receipt by default (no duplicate email)
        rec = dict(
            order_id='9100', billing_email='buyer@example.invalid',
            order_created_at='2026-12-14T12:00:00Z', payment_mode='paid',
            order_items=[dict(name='Dried Lions Mane 1 oz', quantity=2)],
            woo_native_receipt_handled=True,
        )
        r0 = sn.dispatch_notification(self.db, rec, 'order_received', cutoff_iso=self.cutoff,
                                      sender=self.sink, enabled=True, woo_updater=self.woo_sink)
        self.assertEqual(r0['status'], 'recorded')
        self.assertEqual(len(self.sent), 0)

        # 2. Preparing requires physical inventory assignment, NOT reservation alone
        with self.assertRaisesRegex(sn.NotificationBlocked, 'Physical inventory unit assignment required'):
            sn.dispatch_notification(self.db, dict(order_id='9100', billing_email='buyer@example.invalid',
                                                   first_assigned_at='2026-12-14T13:00:00Z'),
                                     'preparing', cutoff_iso=self.cutoff, sender=self.sink, enabled=True)

        prep = dict(
            order_id='9100', billing_email='buyer@example.invalid',
            first_assigned_unit_code='PROD-9100-1', first_assigned_at='2026-12-14T13:00:00Z',
            assigned_contents=[dict(name='Dried Lions Mane 1 oz', quantity=1)],
        )
        r_prep = sn.dispatch_notification(self.db, prep, 'preparing', cutoff_iso=self.cutoff,
                                          sender=self.sink, enabled=True, woo_updater=self.woo_sink)
        self.assertEqual(r_prep['status'], 'sent')
        self.assertIn('physically preparing', self.sent[-1]['body'])
        # Assigning a second unit to the same order does NOT resend preparing email!
        prep2 = dict(prep, first_assigned_unit_code='PROD-9100-2')
        r_prep_dup = sn.dispatch_notification(self.db, prep2, 'preparing', cutoff_iso=self.cutoff,
                                              sender=self.sink, enabled=True)
        self.assertEqual(r_prep_dup['status'], 'duplicate')
        self.assertEqual(len(self.sent), 1)

        # 3. Packaged updates Woo fulfillment status without duplicating ready-for-shipment email
        pkg = dict(
            shipment_id='BOX-9100-A', order_id='9100', billing_email='buyer@example.invalid',
            preparation='ready', packaged_at='2026-12-14T14:00:00Z', partial_shipment=True,
            box_contents=[dict(name='Dried Lions Mane 1 oz', quantity=1)],
        )
        r_pkg = sn.dispatch_notification(self.db, pkg, 'packaged', cutoff_iso=self.cutoff,
                                         sender=self.sink, enabled=True, woo_updater=self.woo_sink)
        self.assertEqual(r_pkg['status'], 'recorded')
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn('status', r_pkg['woo_payload'])

        # 4. Ready for shipment requires scheduled pickup or planned drop-off when enforced
        ready_no_pickup = dict(
            self.shipment, shipment_id='BOX-9100-A', order_id='9100', billing_email='buyer@example.invalid',
            partial_shipment=True,
        )
        with self.assertRaisesRegex(sn.NotificationBlocked, 'Scheduled carrier pickup'):
            sn.dispatch_notification(self.db, ready_no_pickup, 'ready_for_shipment', cutoff_iso=self.cutoff,
                                     sender=self.sink, enabled=True, require_pickup_scheduled=True)

        ready_with_pickup = dict(
            ready_no_pickup, pickup_scheduled_date='2026-12-15', pickup_confirmation='WTC9100',
            pickup_recorded_at='2026-12-14T15:30:00Z',
        )
        r_ready = sn.dispatch_notification(self.db, ready_with_pickup, 'ready_for_shipment', cutoff_iso=self.cutoff,
                                           sender=self.sink, enabled=True, woo_updater=self.woo_sink,
                                           require_pickup_scheduled=True)
        self.assertEqual(r_ready['status'], 'sent')
        self.assertIn('2026-12-15', self.sent[-1]['body'])
        self.assertIn('has not yet taken custody', self.sent[-1]['body'])
        self.assertNotIn('status', r_ready['woo_payload'])

        # 5. Shipped (carrier_handover) triggers only on actual handover
        shipped = dict(ready_with_pickup, handoff_at='2026-12-15T16:00:00Z')
        r_ship = sn.dispatch_notification(self.db, shipped, 'shipped', cutoff_iso=self.cutoff,
                                          sender=self.sink, enabled=True, woo_updater=self.woo_sink)
        self.assertEqual(r_ship['status'], 'sent')
        self.assertNotIn('status', r_ship['woo_payload'])

        # 6. Delivered requires evidence; partial shipment does NOT complete Woo order
        with self.assertRaisesRegex(sn.NotificationBlocked, 'Verified delivery evidence'):
            sn.dispatch_notification(self.db, dict(shipped, delivered_at='2026-12-18T18:00:00Z'),
                                     'delivered', cutoff_iso=self.cutoff, sender=self.sink, enabled=True)

        deliv_partial = dict(shipped, delivered_at='2026-12-18T18:00:00Z',
                             delivery_evidence='USPS delivered front porch', all_order_units_delivered=False)
        r_deliv_p = sn.dispatch_notification(self.db, deliv_partial, 'delivered', cutoff_iso=self.cutoff,
                                             sender=self.sink, enabled=True, woo_updater=self.woo_sink)
        self.assertEqual(r_deliv_p['status'], 'sent')
        self.assertNotIn('status', r_deliv_p['woo_payload'])

        # Final non-partial delivery DOES complete Woo order
        deliv_final = dict(
            deliv_partial, shipment_id='BOX-9100-B', tracking_number='9400111899223456789099',
            partial_shipment=False, all_order_units_delivered=True,
        )
        r_deliv_f = sn.dispatch_notification(self.db, deliv_final, 'delivered', cutoff_iso=self.cutoff,
                                             sender=self.sink, enabled=True, woo_updater=self.woo_sink)
        self.assertEqual(r_deliv_f['status'], 'sent')
        self.assertEqual(r_deliv_f['woo_payload'].get('status'), 'completed')


if __name__ == '__main__':
    unittest.main()
