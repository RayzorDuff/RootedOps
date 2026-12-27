from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations' / 'commerce'))
import shipment_notifications as sn  # noqa: E402


class FakeWooFulfillmentEndpoint:
    """In-memory twin of `/wp-json/rootedops/v1/orders/{id}/fulfillment-events`."""

    def __init__(self):
        self.events = {}  # (order_id, event_key) -> entry
        self.emails = []  # emitted WooCommerce emails
        self.deliver_calls = 0
        self.reconcile_calls = 0

    def deliver(self, order_id, event):
        self.deliver_calls += 1
        key = event['event_key']
        existing = self.events.get((order_id, key))
        if existing:
            return dict(
                status='duplicate',
                prior_status=existing['status'],
                event_key=key,
                email_id=existing['email_id'],
                email_sent=False,
            )
        email_map = {
            'preparing': 'rootedops_order_preparing',
            'ready_for_pickup': 'rootedops_shipment_ready',
            'carrier_handover': 'rootedops_carrier_handover',
            'delivered': 'rootedops_shipment_delivered',
            'ready_for_customer_pickup': 'rootedops_customer_pickup_ready',
            'customer_collected': 'rootedops_customer_collected',
            'ready_for_local_delivery': 'rootedops_local_delivery_ready',
            'local_delivery_started': 'rootedops_local_delivery_started',
            'local_delivery_completed': 'rootedops_local_delivery_completed',
        }
        email_id = email_map.get(event['milestone'])
        sent = bool(event.get('send_email') and email_id)
        if sent:
            self.emails.append((order_id, email_id, event))
        entry = dict(status='sent' if sent else 'recorded', email_id=email_id, event=event)
        self.events[(order_id, key)] = entry
        return dict(
            status=entry['status'],
            event_key=key,
            email_id=email_id,
            email_sent=sent,
        )

    def reconcile(self, order_id, event_key):
        self.reconcile_calls += 1
        existing = self.events.get((order_id, event_key))
        if existing:
            return dict(found=True, status=existing['status'], email_id=existing['email_id'])
        return dict(found=False)


class ShipmentNotificationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.woo = FakeWooFulfillmentEndpoint()
        self.cutoff = '2026-12-14T00:00:00Z'
        self.shipment = dict(
            shipment_id='BOX-1001',
            order_id='9001',
            order_created_at='2026-12-14T10:00:00Z',
            carrier='USPS',
            service='USPS Ground Advantage',
            tracking_number='9400111899223456789012',
            postage_mode='production',
            print_state='confirmed',
            print_confirmed_at='2026-12-14T15:00:00Z',
            handoff_at=None,
            partial_shipment=True,
            box_contents=[dict(name="Lion's Mane Grow Kit", quantity=1)],
        )

    def test_no_direct_smtp_transport_remains_in_module(self):
        self.assertFalse(hasattr(sn, 'smtp_sender'))
        self.assertFalse(hasattr(sn, 'smtplib'))

    def test_disabled_by_default_and_blocks_premature_handover(self):
        with self.assertRaisesRegex(sn.NotificationBlocked, 'disabled'):
            sn.dispatch_notification(self.db, self.shipment, 'ready_for_pickup',
                                     cutoff_iso=self.cutoff, deliver=self.woo.deliver, enabled=False)
        with self.assertRaisesRegex(sn.NotificationBlocked, 'Missing persisted timestamp'):
            sn.dispatch_notification(self.db, self.shipment, 'carrier_handover',
                                     cutoff_iso=self.cutoff, deliver=self.woo.deliver, enabled=True)
        self.assertEqual(self.woo.emails, [])

    def test_two_distinct_milestones_idempotency_and_partial_contents(self):
        r1 = sn.dispatch_notification(self.db, self.shipment, 'ready_for_pickup',
                                      cutoff_iso=self.cutoff, deliver=self.woo.deliver,
                                      reconcile=self.woo.reconcile, enabled=True)
        self.assertEqual(r1['status'], 'sent')
        self.assertEqual(r1['email_id'], 'rootedops_shipment_ready')
        self.assertTrue(r1['event']['partial_shipment'])
        self.assertEqual(
            r1['event']['tracking_url'],
            'https://tools.usps.com/go/TrackConfirmAction?tLabels=9400111899223456789012',
        )
        # Duplicate refresh/reprint does not call WooCommerce again or send a second email.
        r1_dup = sn.dispatch_notification(self.db, self.shipment, 'ready_for_pickup',
                                          cutoff_iso=self.cutoff, deliver=self.woo.deliver,
                                          reconcile=self.woo.reconcile, enabled=True)
        self.assertEqual(r1_dup['status'], 'duplicate')
        self.assertEqual(len(self.woo.emails), 1)
        self.assertEqual(self.woo.deliver_calls, 1)

        # Actual carrier handover sends the second distinct WooCommerce milestone.
        handed = dict(self.shipment, handoff_at='2026-12-14T18:30:00Z')
        r2 = sn.dispatch_notification(self.db, handed, 'carrier_handover',
                                      cutoff_iso=self.cutoff, deliver=self.woo.deliver,
                                      reconcile=self.woo.reconcile, enabled=True)
        self.assertEqual(r2['status'], 'sent')
        self.assertEqual(r2['email_id'], 'rootedops_carrier_handover')
        self.assertEqual(len(self.woo.emails), 2)

    def test_ambiguous_response_reconciliation_when_woo_already_sent_prevents_duplicate(self):
        # Simulate WooCommerce completing delivery & sending the email, then HTTP response timing out.
        def timeout_after_woo_processed(order_id, event):
            self.woo.deliver(order_id, event)
            raise TimeoutError('read timeout after WooCommerce sent email')

        res1 = sn.dispatch_notification(
            self.db, self.shipment, 'ready_for_pickup',
            cutoff_iso=self.cutoff, deliver=timeout_after_woo_processed,
            reconcile=self.woo.reconcile, enabled=True,
        )
        self.assertEqual(res1['status'], 'ambiguous_review_required')
        self.assertEqual(len(self.woo.emails), 1)

        # Without a reconcile callback, stay fail-closed and never resend blind.
        res_blind = sn.dispatch_notification(
            self.db, self.shipment, 'ready_for_pickup',
            cutoff_iso=self.cutoff, deliver=self.woo.deliver, reconcile=None, enabled=True,
        )
        self.assertEqual(res_blind['status'], 'ambiguous_review_required')
        self.assertEqual(len(self.woo.emails), 1)

        # With reconciliation, RootedOps queries WooCommerce, sees event was already sent, and reconciles cleanly.
        res2 = sn.dispatch_notification(
            self.db, self.shipment, 'ready_for_pickup',
            cutoff_iso=self.cutoff, deliver=self.woo.deliver,
            reconcile=self.woo.reconcile, enabled=True,
        )
        self.assertEqual(res2['status'], 'reconciled_delivered')
        self.assertEqual(res2['prior_status'], 'sent')
        self.assertFalse(res2['email_sent'])
        self.assertEqual(len(self.woo.emails), 1)
        self.assertEqual(self.woo.reconcile_calls, 1)

        # Subsequent sync sees local durable sent state and returns duplicate without hitting WooCommerce.
        res3 = sn.dispatch_notification(
            self.db, self.shipment, 'ready_for_pickup',
            cutoff_iso=self.cutoff, deliver=self.woo.deliver,
            reconcile=self.woo.reconcile, enabled=True,
        )
        self.assertEqual(res3['status'], 'duplicate')
        self.assertEqual(len(self.woo.emails), 1)

    def test_ambiguous_response_reconciliation_retries_when_woo_never_received_event(self):
        def timeout_before_woo(_order_id, _event):
            raise TimeoutError('connect timeout before reaching WooCommerce')

        res1 = sn.dispatch_notification(
            self.db, self.shipment, 'ready_for_pickup',
            cutoff_iso=self.cutoff, deliver=timeout_before_woo,
            reconcile=self.woo.reconcile, enabled=True,
        )
        self.assertEqual(res1['status'], 'ambiguous_review_required')
        self.assertEqual(len(self.woo.emails), 0)

        # Reconcile confirms WooCommerce never persisted the event, so retry delivers it exactly once.
        res2 = sn.dispatch_notification(
            self.db, self.shipment, 'ready_for_pickup',
            cutoff_iso=self.cutoff, deliver=self.woo.deliver,
            reconcile=self.woo.reconcile, enabled=True,
        )
        self.assertEqual(res2['status'], 'sent')
        self.assertEqual(len(self.woo.emails), 1)

    def test_full_six_milestone_lifecycle_and_partial_shipments_without_customer_email_pii(self):
        # Note: RootedOps does not require or transmit billing_email; WooCommerce owns customer identity.
        rec = dict(
            order_id='9100',
            order_created_at='2026-12-14T12:00:00Z',
            payment_mode='paid',
            order_items=[dict(name='Dried Lions Mane 1 oz', quantity=2)],
        )
        r0 = sn.dispatch_notification(self.db, rec, 'order_received', cutoff_iso=self.cutoff,
                                      deliver=self.woo.deliver, enabled=True)
        self.assertEqual(r0['status'], 'recorded')
        self.assertFalse(r0['email_sent'])
        self.assertEqual(len(self.woo.emails), 0)

        # Preparing requires physical inventory assignment, NOT reservation alone.
        with self.assertRaisesRegex(sn.NotificationBlocked, 'Physical inventory unit assignment required'):
            sn.dispatch_notification(self.db, dict(order_id='9100', order_created_at='2026-12-14T12:00:00Z',
                                                   first_assigned_at='2026-12-14T13:00:00Z'),
                                     'preparing', cutoff_iso=self.cutoff, deliver=self.woo.deliver, enabled=True)

        prep = dict(
            order_id='9100',
            order_created_at='2026-12-14T12:00:00Z',
            first_assigned_unit_code='PROD-9100-1',
            first_assigned_at='2026-12-14T13:00:00Z',
            assigned_contents=[dict(name='Dried Lions Mane 1 oz', quantity=2)],
        )
        r_prep = sn.dispatch_notification(self.db, prep, 'preparing', cutoff_iso=self.cutoff,
                                          deliver=self.woo.deliver, enabled=True)
        self.assertEqual(r_prep['status'], 'sent')
        self.assertEqual(r_prep['email_id'], 'rootedops_order_preparing')
        self.assertNotIn('billing_email', r_prep['event'])

        # Assigning a second unit does NOT resend preparing email.
        r_prep_dup = sn.dispatch_notification(
            self.db, dict(prep, first_assigned_unit_code='PROD-9100-2'), 'preparing',
            cutoff_iso=self.cutoff, deliver=self.woo.deliver, enabled=True,
        )
        self.assertEqual(r_prep_dup['status'], 'duplicate')
        self.assertEqual(len(self.woo.emails), 1)

        # Packaged records metadata without duplicating ready-for-shipment email.
        pkg = dict(
            shipment_id='BOX-9100-A', order_id='9100', order_created_at='2026-12-14T12:00:00Z',
            preparation='ready', packaged_at='2026-12-14T14:00:00Z', partial_shipment=True,
            box_contents=[dict(name='Dried Lions Mane 1 oz', quantity=1)],
        )
        r_pkg = sn.dispatch_notification(self.db, pkg, 'packaged', cutoff_iso=self.cutoff,
                                         deliver=self.woo.deliver, enabled=True)
        self.assertEqual(r_pkg['status'], 'recorded')
        self.assertEqual(len(self.woo.emails), 1)

        # Ready for shipment requires scheduled pickup or planned drop-off when enforced.
        ready_no_pickup = dict(
            self.shipment, shipment_id='BOX-9100-A', order_id='9100', partial_shipment=True,
            box_contents=[dict(name='Dried Lions Mane 1 oz', quantity=1)],
        )
        with self.assertRaisesRegex(sn.NotificationBlocked, 'Scheduled carrier pickup'):
            sn.dispatch_notification(self.db, ready_no_pickup, 'ready_for_shipment', cutoff_iso=self.cutoff,
                                     deliver=self.woo.deliver, enabled=True, require_pickup_scheduled=True)

        ready_with_pickup = dict(
            ready_no_pickup, pickup_scheduled_date='2026-12-15', pickup_confirmation='WTC9100',
            pickup_recorded_at='2026-12-14T15:30:00Z',
        )
        r_ready = sn.dispatch_notification(self.db, ready_with_pickup, 'ready_for_shipment', cutoff_iso=self.cutoff,
                                           deliver=self.woo.deliver, enabled=True, require_pickup_scheduled=True)
        self.assertEqual(r_ready['status'], 'sent')
        self.assertEqual(r_ready['event']['pickup_scheduled_date'], '2026-12-15')

        # Shipped (carrier_handover) triggers only on actual handover.
        shipped = dict(ready_with_pickup, handoff_at='2026-12-15T16:00:00Z')
        r_ship = sn.dispatch_notification(self.db, shipped, 'shipped', cutoff_iso=self.cutoff,
                                          deliver=self.woo.deliver, enabled=True)
        self.assertEqual(r_ship['status'], 'sent')

        # Delivered requires evidence; defaults to opt-in (send_delivered_email=False).
        with self.assertRaisesRegex(sn.NotificationBlocked, 'Verified delivery evidence'):
            sn.dispatch_notification(self.db, dict(shipped, delivered_at='2026-12-18T18:00:00Z'),
                                     'delivered', cutoff_iso=self.cutoff, deliver=self.woo.deliver, enabled=True)

        deliv_off = dict(shipped, delivered_at='2026-12-18T18:00:00Z',
                         delivery_evidence='USPS delivered front porch', send_delivered_email=False)
        r_deliv_off = sn.dispatch_notification(self.db, deliv_off, 'delivered', cutoff_iso=self.cutoff,
                                               deliver=self.woo.deliver, enabled=True)
        self.assertEqual(r_deliv_off['status'], 'recorded')
        self.assertEqual(len(self.woo.emails), 3)

        # Second partial box with delivered email enabled sends WooCommerce delivered email.
        deliv_on = dict(
            deliv_off, shipment_id='BOX-9100-B', tracking_number='9400111899223456789099',
            partial_shipment=False, all_order_units_delivered=True, send_delivered_email=True,
        )
        r_deliv_on = sn.dispatch_notification(self.db, deliv_on, 'delivered', cutoff_iso=self.cutoff,
                                              deliver=self.woo.deliver, enabled=True)
        self.assertEqual(r_deliv_on['status'], 'sent')
        self.assertEqual(r_deliv_on['email_id'], 'rootedops_shipment_delivered')
        self.assertEqual(len(self.woo.emails), 4)

    def test_historical_order_blocked_even_when_handover_recorded_after_cutoff(self):
        hist_order = dict(
            order_id='240',
            order_created_at='2026-12-13T16:00:00Z',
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
                delivered_at='2026-12-17T18:00:00Z',
                delivery_evidence='USPS delivered',
                box_contents=[dict(name='Synthetic Kit', quantity=1)],
            )],
        )
        with self.assertRaisesRegex(sn.NotificationBlocked, 'Historical order precedes notification cutoff'):
            sn.sync_order_notifications(
                self.db, hist_order, cutoff_iso=self.cutoff, deliver=self.woo.deliver,
                reconcile=self.woo.reconcile, enabled=True, require_order_created_at=True,
            )
        with self.assertRaisesRegex(sn.NotificationBlocked, 'Historical order precedes notification cutoff'):
            sn.dispatch_notification(
                self.db,
                dict(self.shipment, order_created_at='2026-12-13T16:00:00Z', handoff_at='2026-12-15T12:00:00Z'),
                'carrier_handover', cutoff_iso=self.cutoff, deliver=self.woo.deliver, enabled=True,
            )
        self.assertEqual(self.woo.emails, [])

    def test_sync_order_notifications_delivered_opt_in_and_origin_validation(self):
        with self.assertRaisesRegex(ValueError, 'reviewed WooCommerce origin'):
            sn.woo_event_transport('https://evil.example', 'Basic abc')
        with self.assertRaisesRegex(ValueError, 'reviewed WooCommerce origin'):
            sn.woo_event_transport('http://127.0.0.1:8080', 'Basic abc', allow_http_loopback=False)
        deliver, reconcile = sn.woo_event_transport('https://dankmushrooms.net', 'Basic c3ludGhldGljOnN5bnRoZXRpYw==')
        self.assertTrue(callable(deliver) and callable(reconcile))

        order_snap = dict(
            order_id='9200',
            order_created_at='2026-12-15T10:00:00Z',
            payment_mode='paid',
            order_items=[dict(name='Blue Oyster Grain Spawn', quantity=1)],
            all_units_boxed=True,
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
        results = sn.sync_order_notifications(
            self.db, order_snap, cutoff_iso=self.cutoff, deliver=self.woo.deliver,
            reconcile=self.woo.reconcile, enabled=True,
            require_pickup_scheduled=True, send_delivered_email=False,
        )
        statuses = {r['idempotency_key']: r['status'] for r in results}
        self.assertEqual(statuses['order:9200:order_received'], 'recorded')
        # Handover and delivery already happened: preparing and ready are recorded, not emailed.
        self.assertEqual(statuses['order:9200:preparing'], 'recorded')
        self.assertEqual(statuses['BOX-9200:packaged'], 'recorded')
        self.assertEqual(statuses['BOX-9200:ready_for_pickup:9400111899223456789200'], 'recorded')
        self.assertEqual(statuses['BOX-9200:carrier_handover:9400111899223456789200'], 'recorded')
        self.assertEqual(statuses['BOX-9200:delivered:9400111899223456789200'], 'recorded')
        self.assertEqual(self.woo.emails, [])

        # Re-running sync sends zero additional emails.
        results2 = sn.sync_order_notifications(
            self.db, order_snap, cutoff_iso=self.cutoff, deliver=self.woo.deliver,
            reconcile=self.woo.reconcile, enabled=True,
            require_pickup_scheduled=True, send_delivered_email=False,
        )
        self.assertTrue(all(r['status'] == 'duplicate' for r in results2))
        self.assertEqual(self.woo.emails, [])

    def test_curl_timeout_exit_28_maps_to_timeout_error_for_ambiguous_handling(self):
        class FakeCompleted:
            returncode = 28
            stdout = ''
            stderr = 'Operation timed out'

        deliver, _ = sn.woo_event_transport('https://dankmushrooms.net', 'Basic c3ludGhldGljOnN5bnRoZXRpYw==')
        with patch.object(sn.subprocess, 'run', return_value=FakeCompleted()):
            res = sn.dispatch_notification(
                self.db, self.shipment, 'ready_for_pickup',
                cutoff_iso=self.cutoff, deliver=deliver, enabled=True,
            )
        self.assertEqual(res['status'], 'ambiguous_review_required')

    def test_interrupted_in_flight_sending_claim_escalates_ambiguous_never_resends(self):
        # Simulate crash inside WooCommerce after pre-send 'sending' claim and external mail handoff.
        ship = dict(self.shipment, handoff_at='2026-12-16T15:13:00-07:00')
        def timeout_deliver(order_id, event):
            raise TimeoutError('Connection dropped after WooCommerce started wp_mail')

        res1 = sn.dispatch_notification(
            self.db, ship, 'carrier_handover',
            cutoff_iso=self.cutoff, deliver=timeout_deliver,
            reconcile=lambda oid, key: dict(found=True, status='sending', email_id='rootedops_carrier_handover'),
            enabled=True,
        )
        self.assertEqual(res1['status'], 'ambiguous_review_required')

        # Subsequent retry reconciles against WooCommerce: 'sending' MUST stay ambiguous (no duplicate resend).
        deliver_called = []
        res2 = sn.dispatch_notification(
            self.db, ship, 'carrier_handover',
            cutoff_iso=self.cutoff, deliver=lambda oid, ev: deliver_called.append(ev) or {'status': 'sent'},
            reconcile=lambda oid, key: dict(found=True, status='sending', email_id='rootedops_carrier_handover'),
            enabled=True,
        )
        self.assertEqual(res2['status'], 'ambiguous_review_required')
        self.assertEqual(res2['prior_status'], 'sending')
        self.assertEqual(deliver_called, [])

        # If WooCommerce explicitly persisted status='failed' (wp_mail returned false), retry is safe.
        res3 = sn.dispatch_notification(
            self.db, ship, 'carrier_handover',
            cutoff_iso=self.cutoff, deliver=self.woo.deliver,
            reconcile=lambda oid, key: dict(found=True, status='failed', email_id='rootedops_carrier_handover'),
            enabled=True,
        )
        self.assertEqual(res3['status'], 'sent')
        self.assertEqual(len(self.woo.emails), 1)

    def corrected_order(self, **box):
        base = dict(self.shipment, preparation='ready', packaged_at='2026-12-14T14:00:00Z', dropoff_planned=True,
                    postage_mode='manual', manual_receipt=True, postage_recorded_at='2026-12-14T15:00:00Z',
                    print_state='unqueued')
        return dict(order_id='9001', order_created_at='2026-12-14T10:00:00Z', order_status='processing',
                    boxes=[dict(base, **box)])

    def sync(self, order):
        return sn.sync_order_notifications(self.db, order, cutoff_iso=self.cutoff, deliver=self.woo.deliver,
                                           reconcile=self.woo.reconcile, enabled=True)

    def emails(self):
        return [(email, event.get('tracking_number')) for _, email, event in self.woo.emails]

    def test_unsupported_carrier_is_blocked_then_sent_once_after_correction(self):
        with self.assertRaises(sn.NotificationBlocked):
            self.sync(self.corrected_order(carrier='Local courier', tracking_number='LC-1', handoff_at='2026-12-14T18:00:00Z'))
        self.assertEqual(self.emails(), [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM shipment_notifications WHERE tracking_number<>''").fetchone(), (0,))
        fixed = self.corrected_order(carrier='UPS', tracking_number='1Z0000000000000001', handoff_at='2026-12-14T18:00:00Z')
        self.sync(fixed); self.sync(fixed)
        self.assertEqual(self.emails(), [('rootedops_carrier_handover', '1Z0000000000000001')])

    def test_corrected_tracking_after_handover_sends_one_new_handover_email(self):
        handoff = '2026-12-14T18:00:00Z'
        self.sync(self.corrected_order(handoff_at=handoff))
        self.woo.emails.clear()
        corrected = self.corrected_order(handoff_at=handoff, tracking_number='9400111899223456789999')
        for _ in range(2):
            self.sync(corrected)
        self.assertEqual(self.emails(), [('rootedops_carrier_handover', '9400111899223456789999')])
        # The ready milestone of the new number is still recorded, without another email.
        self.assertEqual(self.woo.events[('9001', 'BOX-1001:ready_for_pickup:9400111899223456789999')]['status'], 'recorded')

    def test_carrier_only_correction_is_not_announced_again(self):
        order = self.corrected_order(tracking_number='940011189922345678', handoff_at='2026-12-14T18:00:00Z')
        self.sync(order); sent = self.emails()
        order['boxes'][0]['carrier'] = 'FEDEX'
        self.sync(order)
        self.assertEqual(self.emails(), sent)

    def test_customer_pickup_lifecycle_and_carrier_isolation(self):
        pickup_order = dict(
            order_id='910',
            order_created_at='2026-12-16T09:00:00Z',
            fulfillment_method='pickup',
            payment_mode='paid',
            order_items=[dict(name='Blue Oyster 1 lb', quantity=1)],
            first_assigned_unit_code='PROD-PKP-1',
            first_assigned_at='2026-12-16T09:30:00Z',
            assigned_contents=[dict(name='Blue Oyster 1 lb', quantity=1)],
            boxes=[dict(
                shipment_id='PKP-BOX-910',
                fulfillment_method='pickup',
                preparation='ready',
                packaged_at='2026-12-16T10:00:00Z',
                handoff_at='2026-12-16T13:30:00Z',
                delivered_at='2026-12-16T13:30:00Z',
                delivery_evidence='Customer collected at pickup counter',
                box_contents=[dict(name='Blue Oyster 1 lb', quantity=1)],
            )],
        )
        # Carrier milestones MUST be blocked on pickup boxes
        with self.assertRaisesRegex(sn.NotificationBlocked, 'commercial shipping'):
            sn.validate_milestone_evidence(
                {**pickup_order['boxes'][0], 'order_id': '910', 'order_created_at': '2026-12-16T09:00:00Z'},
                'carrier_handover',
                cutoff_iso=self.cutoff,
            )
        results = sn.sync_order_notifications(
            self.db, pickup_order, cutoff_iso=self.cutoff,
            deliver=self.woo.deliver, reconcile=self.woo.reconcile, enabled=True,
        )
        milestones = [r['event']['milestone'] for r in results]
        self.assertEqual(milestones, ['order_received', 'preparing', 'ready_for_customer_pickup', 'customer_collected'])
        # Collection already happened, so "ready for pickup" is no longer announced.
        emailed = [(eid, ev['milestone']) for _, eid, ev in self.woo.emails]
        self.assertEqual(emailed, [
            ('rootedops_order_preparing', 'preparing'),
        ])
        for r in results:
            ev = r['event']
            self.assertEqual(ev['fulfillment_method'], 'pickup')
            self.assertNotIn('carrier', ev)
            self.assertNotIn('tracking_number', ev)
            self.assertNotIn('tracking_url', ev)

    def test_local_delivery_lifecycle_and_carrier_isolation(self):
        local_order = dict(
            order_id='911',
            order_created_at='2026-12-16T09:00:00Z',
            fulfillment_method='local_delivery',
            payment_mode='paid',
            order_items=[dict(name='Lions Mane 1 lb', quantity=2)],
            first_assigned_unit_code='PROD-LOC-1',
            first_assigned_at='2026-12-16T09:30:00Z',
            assigned_contents=[dict(name='Lions Mane 1 lb', quantity=2)],
            boxes=[dict(
                shipment_id='LOC-BOX-911',
                fulfillment_method='local_delivery',
                preparation='ready',
                packaged_at='2026-12-16T10:00:00Z',
                handoff_at='2026-12-16T10:30:00Z',
                delivered_at='2026-12-16T11:15:00Z',
                delivery_evidence='Left on covered front porch per customer note',
                box_contents=[dict(name='Lions Mane 1 lb', quantity=2)],
            )],
        )
        # Carrier and pickup milestones MUST be blocked on local delivery boxes
        for wrong in ('ready_for_pickup', 'carrier_handover', 'ready_for_customer_pickup'):
            with self.assertRaises(sn.NotificationBlocked):
                sn.validate_milestone_evidence(
                    {**local_order['boxes'][0], 'order_id': '911', 'order_created_at': '2026-12-16T09:00:00Z'},
                    wrong,
                    cutoff_iso=self.cutoff,
                )
        results = sn.sync_order_notifications(
            self.db, local_order, cutoff_iso=self.cutoff,
            deliver=self.woo.deliver, reconcile=self.woo.reconcile, enabled=True,
            send_delivered_email=True,
        )
        milestones = [r['event']['milestone'] for r in results]
        self.assertEqual(milestones, ['order_received', 'preparing', 'ready_for_local_delivery', 'local_delivery_started', 'local_delivery_completed'])
        emailed = [(eid, ev['milestone']) for _, eid, ev in self.woo.emails]
        self.assertEqual(emailed, [
            ('rootedops_order_preparing', 'preparing'),
            ('rootedops_local_delivery_completed', 'local_delivery_completed'),
        ])
        for r in results:
            ev = r['event']
            self.assertEqual(ev['fulfillment_method'], 'local_delivery')
            self.assertNotIn('carrier', ev)
            self.assertNotIn('tracking_number', ev)
            self.assertNotIn('tracking_url', ev)

        # Historical local delivery / pickup orders preceding cutoff remain strictly suppressed
        hist = dict(local_order, order_id='214', order_created_at='2026-12-10T09:00:00Z')
        with self.assertRaisesRegex(sn.NotificationBlocked, 'Historical order'):
            sn.sync_order_notifications(
                self.db, hist, cutoff_iso=self.cutoff,
                deliver=self.woo.deliver, reconcile=self.woo.reconcile, enabled=True,
            )

    def step(self, method, *stages, boxed=True, **options):
        """Run the worker once with a box that has reached exactly these stages, recorded just now."""
        now = (datetime.now(timezone.utc) - timedelta(hours=options.pop('hours_ago', 0))).isoformat()
        box = dict(self.shipment, order_id='77', shipment_id='BOX-77', fulfillment_method=method, partial_shipment=False,
                   dropoff_planned=method == 'shipping', pickup_recorded_at=now)
        if method != 'shipping':
            for name in ('carrier', 'service', 'tracking_number', 'postage_mode'):
                box.pop(name)
        if 'ready' in stages:
            box.update(preparation='ready', packaged_at=now)
        else:
            box['print_state'] = 'unqueued'
        if 'out' in stages:
            box['handoff_at'] = now
        if 'done' in stages:
            box.update(delivered_at=now, delivery_evidence='Recorded')
        order = dict(order_id='77', order_created_at='2026-12-14T10:00:00Z', order_status='processing', payment_mode='paid',
                     order_items=box['box_contents'], fulfillment_method=method, all_units_boxed=boxed,
                     boxes=[box] if stages and stages != ('assigned',) else [])
        if stages:
            order.update(first_assigned_unit_code='LOT-1', first_assigned_at=now, assigned_contents=box['box_contents'])
        before = len(self.woo.emails)
        for _ in range(2):  # Every step is evaluated again on the next run.
            sn.sync_order_notifications(self.db, order, cutoff_iso=self.cutoff, deliver=self.woo.deliver,
                                        reconcile=self.woo.reconcile, enabled=True, send_delivered_email=True,
                                        send_collected_email=True, max_age_hours=options.get('max_age', 24))
        return [event['milestone'] for _, _, event in self.woo.emails[before:]]

    def test_each_method_sends_its_own_sequence_once(self):
        expected = {
            'pickup': [(('assigned',), ['preparing']), (('ready',), ['ready_for_customer_pickup']),
                       (('ready', 'done'), ['customer_collected'])],
            'local_delivery': [(('assigned',), ['preparing']), (('ready',), ['ready_for_local_delivery']),
                               (('ready', 'out'), ['local_delivery_started']),
                               (('ready', 'out', 'done'), ['local_delivery_completed'])],
            'shipping': [(('assigned',), ['preparing']), (('ready',), ['ready_for_pickup']),
                         (('ready', 'out'), ['carrier_handover']), (('ready', 'out', 'done'), ['delivered'])],
        }
        for method, steps in expected.items():
            with self.subTest(method):
                self.setUp()
                self.assertEqual(self.step(method), [], 'viewing or reserving an order sends nothing')
                for stages, emails in steps:
                    self.assertEqual(self.step(method, *stages), emails, stages)

    def test_restarted_worker_does_not_announce_old_steps(self):
        # The timer was off while the whole order was prepared and collected (production order 261).
        self.assertEqual(self.step('pickup', 'ready', 'done', hours_ago=30), [])
        self.assertTrue(all(row['status'] == 'recorded' for row in self.woo.events.values()))
        # Recorded steps stay recorded, also when the limit is raised later.
        self.assertEqual(self.step('pickup', 'ready', 'done', hours_ago=30, max_age=168), [])
        # A short interruption still sends what is true now.
        self.setUp()
        self.assertEqual(self.step('pickup', 'ready', 'done', hours_ago=2), ['customer_collected'])

    def test_partly_packed_order_is_still_being_prepared(self):
        self.assertEqual(self.step('pickup', 'ready', 'done', boxed=False), ['preparing', 'customer_collected'])


    def test_step_recorded_days_later_sends_no_email(self):
        # An order that was delivered before the system could record it is entered afterwards (production order 267).
        def evidence(milestone):
            return dict(milestone=milestone, event_at=datetime.now(timezone.utc).isoformat())
        for milestone, flag in (('local_delivery_started', 'handoff_recorded_late'), ('carrier_handover', 'handoff_recorded_late'),
                                ('local_delivery_completed', 'delivered_recorded_late'),
                                ('customer_collected', 'delivered_recorded_late'), ('delivered', 'delivered_recorded_late')):
            with self.subTest(milestone):
                self.assertEqual(sn.withheld_reason({flag: True}, evidence(milestone), 24), 'late')
                self.assertEqual(sn.withheld_reason({}, evidence(milestone), 24), '')


if __name__ == '__main__':
    unittest.main()
