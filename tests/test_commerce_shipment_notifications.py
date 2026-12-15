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
        self.assertIn({'key': '_rootedops_notifications_managed', 'value': 'yes'}, r_deliv_f['woo_payload']['meta_data'])

    def test_historical_order_blocked_even_when_handover_recorded_after_cutoff(self):
        # Simulates Dec 13 historical orders (240, 242, 243) whose handover is reconciled on Dec 15 after cutoff!
        hist_order = dict(
            order_id='240',
            order_created_at='2026-12-13T16:00:00Z',
            billing_email='customer@example.invalid',
            first_assigned_unit_code='PROD-240-1',
            first_assigned_at='2026-12-13T17:00:00Z',
            assigned_contents=[dict(name='Synthetic Kit', quantity=1)],
            boxes=[dict(
                shipment_id='BOX-240',
                preparation='ready',
                packaged_at='2026-12-13T18:00:00Z',
                postage_mode='production',
                carrier='USPS',
                service='USPS Ground Advantage',
                tracking_number='9400111899223456789240',
                print_state='confirmed',
                print_confirmed_at='2026-12-13T18:05:00Z',
                pickup_scheduled_date='2026-12-14',
                pickup_recorded_at='2026-12-14T10:00:00Z',
                handoff_at='2026-12-15T01:00:00Z',  # Recorded AFTER cutoff!
                delivered_at='2026-12-17T18:00:00Z',  # Recorded AFTER cutoff!
                delivery_evidence='USPS delivered',
                box_contents=[dict(name='Synthetic Kit', quantity=1)],
            )],
        )
        with self.assertRaisesRegex(sn.NotificationBlocked, 'Historical order precedes notification cutoff'):
            sn.sync_order_notifications(
                self.db, hist_order, cutoff_iso=self.cutoff, sender=self.sink, enabled=True,
                require_order_created_at=True,
            )
        # Also blocked on direct dispatch_notification when order_created_at is before cutoff!
        with self.assertRaisesRegex(sn.NotificationBlocked, 'Historical order precedes notification cutoff'):
            sn.dispatch_notification(
                self.db,
                dict(self.shipment, order_created_at='2026-12-13T16:00:00Z', handoff_at='2026-12-15T12:00:00Z'),
                'carrier_handover', cutoff_iso=self.cutoff, sender=self.sink, enabled=True,
            )
        self.assertEqual(self.sent, [])

    def test_woo_sync_error_does_not_cause_duplicate_email_or_false_ambiguous(self):
        def failing_woo(_order_id, _payload):
            raise TimeoutError('woo timeout after smtp already succeeded')

        res = sn.dispatch_notification(
            self.db, self.shipment, 'ready_for_pickup',
            cutoff_iso=self.cutoff, sender=self.sink, enabled=True, woo_updater=failing_woo,
        )
        self.assertEqual(res['status'], 'sent')
        self.assertEqual(res['woo_sync_error'], 'TimeoutError')
        self.assertEqual(len(self.sent), 1)
        # Retrying does NOT send a duplicate customer email!
        res2 = sn.dispatch_notification(
            self.db, self.shipment, 'ready_for_pickup',
            cutoff_iso=self.cutoff, sender=self.sink, enabled=True, woo_updater=self.woo_sink,
        )
        self.assertEqual(res2['status'], 'duplicate')
        self.assertEqual(len(self.sent), 1)

    def test_delivered_email_opt_in_and_smtp_sender_with_clickable_tracking_links(self):
        from unittest.mock import patch

        received = []

        class FakeSMTP:
            def __init__(self, host, port, timeout=None):
                self.host, self.port, self.timeout = host, port, timeout
                self.started_tls = False
                self.logged_in = None

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def starttls(self):
                self.started_tls = True

            def login(self, user, pw):
                self.logged_in = (user, pw)

            def send_message(self, msg):
                received.append((self.host, self.port, self.started_tls, self.logged_in, msg.as_string()))

        sender = sn.smtp_sender(
            '127.0.0.1', 1025,
            from_addr='Dank Mushrooms Orders <orders@danks.store>',
            reply_to='support@dankmushrooms.net',
            use_tls=False,
        )
        order_snap = dict(
            order_id='9200',
            order_created_at='2026-12-15T10:00:00Z',
            payment_mode='paid',
            billing_email='buyer@example.invalid',
            order_items=[dict(name='Blue Oyster Grain Spawn', quantity=1)],
            first_assigned_unit_code='PROD-9200-1',
            first_assigned_at='2026-12-15T11:00:00Z',
            assigned_contents=[dict(name='Blue Oyster Grain Spawn', quantity=1)],
            boxes=[dict(
                shipment_id='BOX-9200',
                preparation='ready',
                packaged_at='2026-12-15T11:30:00Z',
                postage_mode='production',
                carrier='USPS',
                service='USPS Ground Advantage',
                tracking_number='9400111899223456789200',
                print_state='confirmed',
                print_confirmed_at='2026-12-15T11:45:00Z',
                pickup_scheduled_date='2026-12-16',
                pickup_recorded_at='2026-12-15T12:00:00Z',
                handoff_at='2026-12-16T15:13:00-07:00',
                delivered_at='2026-12-18T14:00:00-07:00',
                delivery_evidence='USPS delivered',
                partial_shipment=False,
                all_order_units_delivered=True,
                box_contents=[dict(name='Blue Oyster Grain Spawn', quantity=1)],
            )],
        )
        with patch.object(sn.smtplib, 'SMTP', FakeSMTP):
            # send_delivered_email=False suppresses delivered email while sending preparing, ready, handover!
            results = sn.sync_order_notifications(
                self.db, order_snap, cutoff_iso=self.cutoff, sender=sender, enabled=True,
                require_pickup_scheduled=True, send_delivered_email=False,
            )
            statuses = {r['idempotency_key']: r['status'] for r in results}
            self.assertEqual(statuses['order:9200:order_received'], 'recorded')
            self.assertEqual(statuses['order:9200:preparing'], 'sent')
            self.assertEqual(statuses['BOX-9200:packaged'], 'recorded')
            self.assertEqual(statuses['BOX-9200:ready_for_pickup:9400111899223456789200'], 'sent')
            self.assertEqual(statuses['BOX-9200:carrier_handover:9400111899223456789200'], 'sent')
            self.assertEqual(statuses['BOX-9200:delivered:9400111899223456789200'], 'recorded')
            self.assertEqual(len(received), 3)
            _, _, _, _, ready_msg = received[1]
            from email import message_from_string
            parsed = message_from_string(ready_msg)
            parts = {p.get_content_type(): p.get_payload(decode=True).decode('utf-8') for p in parsed.walk() if not p.is_multipart()}
            self.assertIn('https://tools.usps.com/go/TrackConfirmAction?tLabels=9400111899223456789200', parts['text/plain'])
            self.assertIn('<a href="https://tools.usps.com/go/TrackConfirmAction?tLabels=9400111899223456789200">', parts['text/html'])
            self.assertEqual(parsed['X-RootedOps-Idempotency-Key'], 'BOX-9200:ready_for_pickup:9400111899223456789200')
            self.assertEqual(parsed['Reply-To'], 'support@dankmushrooms.net')
            # Re-running sync sends zero additional emails!
            results2 = sn.sync_order_notifications(
                self.db, order_snap, cutoff_iso=self.cutoff, sender=sender, enabled=True,
                require_pickup_scheduled=True, send_delivered_email=False,
            )
            self.assertTrue(all(r['status'] == 'duplicate' for r in results2))
            self.assertEqual(len(received), 3)


if __name__ == '__main__':
    unittest.main()
