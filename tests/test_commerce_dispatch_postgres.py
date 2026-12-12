"""Exercise dispatch receipt persistence using the native CI MushroomProcess schema."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrations/commerce'))
from mp_publication import deliver_dispatches
from runtime import connect_test


@unittest.skipUnless(os.environ.get('COMMERCE_STAGING_ONLY') == '1' and
                     os.environ.get('COMMERCE_INBOX_DSN'), 'requires the disposable commerce PostgreSQL service')
class DispatchPostgresTest(unittest.TestCase):
    def test_acknowledge_retry_and_skip_delivered_targets(self):
        connect = connect_test(os.environ['COMMERCE_INBOX_DSN'])
        inventory = Mock(connect=connect)
        site = f'synthetic-dispatch-{uuid4().hex}'
        order_id = 'dispatch-fixture'
        reference = 'synthetic-movement'
        key = ('woocommerce', site, order_id)
        movement = (*key, reference)

        def remove_fixture():
            with connect() as db:
                db.execute("DELETE FROM public.mp_commerce_shipment_delivery WHERE site_key = %s", (site,))
                db.execute("DELETE FROM public.mp_commerce_packages WHERE site_key = %s", (site,))
                db.execute("DELETE FROM public.mp_commerce_shipments WHERE site_key = %s", (site,))
                db.execute("DELETE FROM public.mp_commerce_orders WHERE site_key = %s", (site,))

        self.addCleanup(remove_fixture)
        with connect() as db:
            db.execute("""
                INSERT INTO public.mp_commerce_orders
                    (provider, site_key, external_order_id, revision, status, snapshot)
                VALUES (%s, %s, %s, 1, 'processing', '{}')
                """, key)
            db.execute("""
                INSERT INTO public.mp_commerce_shipments
                    (provider, site_key, external_order_id, movement_reference, payload)
                VALUES (%s, %s, %s, %s, '{}')
                """, movement)
            db.execute("""
                INSERT INTO public.mp_commerce_packages
                    (provider, site_key, external_order_id, reference, method, state)
                VALUES (%s, %s, %s, %s, 'shipping', 'dispatched')
                """, movement)
            db.execute("""
                INSERT INTO public.mp_commerce_shipment_delivery
                    (provider, site_key, movement_reference, target)
                SELECT %s, %s, %s, target FROM (VALUES ('erp'), ('woo')) AS targets(target)
                """, (*key[:2], reference))

        def receipts():
            with connect() as db:
                return {
                    target: (delivered_at, attempts, error)
                    for target, delivered_at, attempts, error in db.execute("""
                        SELECT target, delivered_at, attempts, last_error
                        FROM public.mp_commerce_shipment_delivery WHERE site_key = %s
                        """, (site,))
                }

        config = dict(site_key=site, woo_order_id=order_id, woo_origin='https://' + site)
        woo = Mock(side_effect=[TimeoutError('Synthetic timeout after remote acceptance'),
                                {'status': 'duplicate'}])
        erp = Mock()
        with patch.dict(os.environ, WOO_MP_AUTHORIZATION='synthetic',
                        COMMERCE_SHIPMENT_EVIDENCE_KEY='synthetic'), \
                patch('mp_publication.reconcile_shipment') as reconcile:
            first = deliver_dispatches(inventory, erp, config, request=woo)
            self.assertEqual({r['target']: r['status'] for r in first},
                             {'erp': 'delivered', 'woo': 'target_error'})
            after_failure = receipts()
            self.assertIsNotNone(after_failure['erp'][0])
            self.assertEqual(after_failure['erp'][1:], (1, None))
            self.assertEqual(after_failure['woo'], (None, 1, 'target_error'))

            self.assertEqual(deliver_dispatches(inventory, erp, config, request=woo),
                             [dict(order_id=order_id, target='woo', status='delivered')])
            after_retry = receipts()
            self.assertEqual(after_retry['erp'], after_failure['erp'])
            self.assertIsNotNone(after_retry['woo'][0])
            self.assertEqual(after_retry['woo'][1:], (2, None))

            self.assertEqual(deliver_dispatches(inventory, erp, config, request=woo), [])
            self.assertEqual(receipts(), after_retry)
            reconcile.assert_called_once_with(inventory, erp, key, reference, 'synthetic', production=True)

        self.assertEqual(woo.call_count, 2)
        self.assertEqual(woo.call_args_list[0], woo.call_args_list[1])
        self.assertEqual(woo.call_args.args[-1]['reference'], reference)
