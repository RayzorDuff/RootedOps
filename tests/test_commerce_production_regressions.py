"""Regression tests for Work Package A production fixes (e315ab2..bf01f08)."""
import hmac
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations' / 'commerce'))
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'erpnext' / 'apps' / 'rootedops_commerce'))


class ProductionFixRegressionTests(unittest.TestCase):
    def test_e315ab2_catalog_tax_requests_include_rootedops_user_agent(self):
        import commerce_catalog_tax as cat_tax

        captured = {}

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, _limit=None):
                return b'{"ok": true}'

        class FakeOpener:
            def open(self, req, timeout=0):
                captured['ua'] = req.get_header('User-agent')
                captured['auth'] = req.get_header('Authorization')
                return FakeResp()

        with patch.object(cat_tax, 'build_opener', return_value=FakeOpener()):
            res = cat_tax.request('https://erp.danks.store', 'token k:s', '/api/method/ping')
        self.assertEqual(res, {'ok': True})
        self.assertEqual(captured['ua'], 'RootedOps-Commerce/1.0')
        self.assertEqual(captured['auth'], 'token k:s')

    def test_eb970b3_and_8393c10_notification_sql_schema_and_named_items_fail_closed(self):
        import shipment_notifications as sn

        src = (ROOT / 'integrations' / 'commerce' / 'shipment_notifications.py').read_text()
        self.assertIn('min(a.assigned_at) AS first_assigned_at', src)
        self.assertNotIn('min(a.created_at)', src)
        self.assertNotIn('o.created_at', src)

        woo_lines = {
            '101': {'line_id': '101', 'name': "Freeze-Dried Lion's Mane Mushrooms (1 oz)", 'quantity': 2},
            '102': {'line_id': '102', 'name': 'Freeze-Dried Shiitake Mushrooms (1 oz)', 'quantity': 1},
        }
        items = sn.named_items([('101', 2), ('102', 1)], woo_lines)
        self.assertEqual(items, [
            {'name': "Freeze-Dried Lion's Mane Mushrooms (1 oz)", 'quantity': 2},
            {'name': 'Freeze-Dried Shiitake Mushrooms (1 oz)', 'quantity': 1},
        ])
        with self.assertRaises(sn.NotificationBlocked):
            sn.named_items([('999', 1)], woo_lines)
        with self.assertRaises(sn.NotificationBlocked):
            sn.named_items([('101', 0)], woo_lines)

    def test_235b098_fulfillment_plugin_exposes_order_lines_for_authenticated_reader(self):
        php = (ROOT / 'wordpress' / 'dank-mu-plugins' / 'rootedops-fulfillment.php').read_text()
        self.assertIn("'order_lines' => $order_lines", php)
        self.assertIn("$order->get_items('line_item')", php)

    def test_bf01f08_routine_paid_invoice_aligns_due_date_and_payment_schedule_with_utc_posting_date(self):
        key = 'k' * 40
        schedule_row = SimpleNamespace(due_date='2026-12-15')

        class FakeInvoice:
            name = 'ACC-SINV-2026-TEST'
            grand_total = '29.25'
            posting_date = '2026-12-15'
            due_date = '2026-12-15'
            set_posting_time = 0
            update_stock = 1
            taxes = []
            submitted = False

            def get(self, k, default=None):
                return [schedule_row] if k == 'payment_schedule' else default

            def insert(self):
                # Reproduce exact ERPNext validation: Due Date cannot be before Posting Date
                if self.due_date < self.posting_date:
                    raise ValueError('Due Date cannot be before Posting Date')
                for row in self.get('payment_schedule', []):
                    if row.due_date < self.posting_date:
                        raise ValueError('Payment Schedule Due Date cannot be before Posting Date')

            def submit(self):
                self.submitted = True

        invoice = FakeInvoice()
        payment = MagicMock()
        payment.name = 'ACC-PAY-2026-TEST'

        order = SimpleNamespace(
            name='SAL-ORD-2026-TEST',
            company='Dank Mushrooms, LLC',
            docstatus=1,
            grand_total='29.25',
            currency='USD',
            customer='Web Guest',
            taxes=[],
            check_permission=lambda *a: None,
        )
        state = SimpleNamespace(
            name='woo:danks.store:249',
            sales_order='SAL-ORD-2026-TEST',
            sales_invoice=None,
            payment_entry=None,
            status='processing',
            revision=1797389372,
            check_permission=lambda *a: None,
        )
        clearing = SimpleNamespace(
            name='Clover Clearing - DML',
            company='Dank Mushrooms, LLC',
            account_currency='USD',
            is_group=False,
            disabled=False,
            root_type='Asset',
            account_type='Bank',
            check_permission=lambda *a: None,
        )
        fake_frappe = MagicMock()
        fake_frappe.local.site = 'erp.danks.store'
        fake_frappe.conf = {
            'commerce_routine_order': {
                'enabled': True,
                'erp_site': 'erp.danks.store',
                'site_key': 'danks.store',
                'company': 'Dank Mushrooms, LLC',
                'clearing_account': 'Clover Clearing - DML',
                'policy_id': 'ordinary-colorado-initial',
                'tax_policy_id': 'ordinary-colorado-initial-checkout',
                'merchant_id': 'RSPJX8HT9WWG1',
                'version': 1,
                'valid_from': '2026-12-01',
                'valid_through': '2026-12-31',
            },
            'commerce_clover_capture_pilot': {
                'enabled': True,
                'evidence_hmac': key,
                'merchant_id': 'RSPJX8HT9WWG1',
                'company': 'Dank Mushrooms, LLC',
                'clearing_account': 'Clover Clearing - DML',
            },
        }
        fake_frappe.parse_json = json.loads
        fake_frappe.get_roles.return_value = ['Accounts Manager']
        fake_frappe.get_doc.side_effect = [state, order, clearing]

        data = dict(
            provider='woocommerce',
            site_key='danks.store',
            external_order_id='249',
            processor='clover',
            provider_environment='production',
            verification='verified_adapter',
            state='captured',
            processor_reference_type='clover_ecommerce_charge',
            merchant_id='RSPJX8HT9WWG1',
            payment_id='CLV-249',
            captured_amount='29.25',
            refunded_amount='0.00',
            currency='USD',
            posting_date='2026-12-16',  # UTC date ahead of local 2026-12-15!
            routine_policy_id='ordinary-colorado-initial',
            source_revision=1797389372,
            channel_quote_id='q-249',
        )
        fake_frappe.whitelist = lambda **_: (lambda f: f)
        fake_frappe.local.request = None
        fake_erpnext_pe = SimpleNamespace(get_payment_entry=lambda *a, **kw: payment)
        fake_erpnext_so = SimpleNamespace(make_sales_invoice=lambda *a, **kw: invoice)
        fake_modules = {
            'frappe': fake_frappe,
            'erpnext': SimpleNamespace(),
            'erpnext.accounts': SimpleNamespace(),
            'erpnext.accounts.doctype': SimpleNamespace(),
            'erpnext.accounts.doctype.payment_entry': SimpleNamespace(),
            'erpnext.accounts.doctype.payment_entry.payment_entry': fake_erpnext_pe,
            'erpnext.selling': SimpleNamespace(),
            'erpnext.selling.doctype': SimpleNamespace(),
            'erpnext.selling.doctype.sales_order': SimpleNamespace(),
            'erpnext.selling.doctype.sales_order.sales_order': fake_erpnext_so,
        }
        with patch.dict(sys.modules, fake_modules):
            from rootedops_commerce import clover_payment, routine_order
            sig = hmac.digest(key.encode(), clover_payment.canonical(data), 'sha256').hex()
            with patch.object(clover_payment, 'frappe', fake_frappe), \
                    patch.object(clover_payment, '_authorized', return_value=None), \
                    patch('rootedops_commerce.routine_order.frappe', fake_frappe), \
                    patch('rootedops_commerce.routine_order.verify_capture', return_value=None), \
                    patch('rootedops_commerce.routine_order.require_no_financial_effects', return_value=None), \
                    patch.object(clover_payment, 'lock_receipt', return_value=SimpleNamespace(result=None)), \
                    patch.object(clover_payment, 'finish', side_effect=lambda r, res: res), \
                    patch.object(clover_payment, '_attach_financial_documents', side_effect=lambda d: dict(sales_order=order.name, sales_invoice=d['sales_invoice'], payment_entry=d['payment_entry'])), \
                    patch.object(clover_payment, '_verify_invoice_taxes', return_value=None):
                result = clover_payment.reconcile_capture(json.dumps(data), sig)

        self.assertEqual(invoice.posting_date, '2026-12-16')
        self.assertEqual(invoice.due_date, '2026-12-16')
        self.assertEqual(schedule_row.due_date, '2026-12-16')
        self.assertTrue(invoice.submitted)
        self.assertEqual(result['sales_invoice'], 'ACC-SINV-2026-TEST')
        self.assertEqual(result['payment_entry'], 'ACC-PAY-2026-TEST')

    def test_restore_scripts_retain_fenced_history_and_strip_active_writers(self):
        for rel in ('scripts/commerce_restore.py', 'scripts/full_restore.py'):
            src = (ROOT / rel).read_text()
            self.assertIn('commerce_routine_order_history', src, rel)
            self.assertIn('restored_fenced=True', src, rel)
            self.assertNotIn("pop('commerce_routine_order_history'", src, rel)
            self.assertNotIn("'commerce_routine_order_history','commerce_mp_postage'", src, rel)
            self.assertIn('commerce_notifications', src, rel)

        # Prove that retaining commerce_routine_order_history with enabled=False preserves
        # provenance while still refusing live financial posting via routine_order.policy_for().
        restored_history = {
            'gift-2026-v1': {
                'version': 1,
                'policy_id': 'gift-2026-v1',
                'site_key': 'danks.store',
                'erp_site': 'erp-test.danks.store',
                'enabled': False,
                'restored_fenced': True,
                'valid_from': '2026-12-01',
                'valid_through': '2026-12-31',
                'review_reference': 'gift-review-2026',
            }
        }
        fake_frappe = SimpleNamespace(
            conf={'commerce_routine_order_history': restored_history},
            local=SimpleNamespace(site='erp-test.danks.store'),
        )
        with patch.dict(sys.modules, {'frappe': fake_frappe}):
            from rootedops_commerce import routine_order
            with patch.object(routine_order, 'frappe', fake_frappe):
                with self.assertRaisesRegex(ValueError, 'Reviewed routine financial policy is required'):
                    routine_order.policy_for('danks.store', shipment_receipt_policy_id='gift-2026-v1')
        self.assertEqual(restored_history['gift-2026-v1']['review_reference'], 'gift-review-2026')

    def test_notification_deduplication_survives_repeated_runs_without_resending(self):
        import sqlite3
        import tempfile
        from integrations.commerce import shipment_notifications

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'notifications.sqlite3'
            delivered = []

            def deliver(order_id, event):
                delivered.append((order_id, event))
                return {'status': 'sent', 'email_id': 'rootedops_preparing', 'email_sent': True}

            shipment = {
                'shipment_id': 'ship-1',
                'order_id': '249',
                'site_key': 'danks.store',
                'fulfillment_method': 'shipping',
                'first_assigned_unit_code': 'UNIT-249-1',
                'first_assigned_at': '2026-12-16T01:00:00Z',
                'order_created_at': '2026-12-15T20:00:00Z',
                'assigned_contents': [{'name': 'Freeze-Dried Lions Mane', 'quantity': 2}],
            }
            with sqlite3.connect(db_path) as conn:
                first = shipment_notifications.dispatch_notification(
                    conn, shipment, 'preparing',
                    cutoff_iso='2026-11-26T07:00:00Z', deliver=deliver, enabled=True,
                )
            # Re-open SQLite DB (simulating an ordinary upgrade/service restart)
            with sqlite3.connect(db_path) as conn:
                second = shipment_notifications.dispatch_notification(
                    conn, shipment, 'preparing',
                    cutoff_iso='2026-11-26T07:00:00Z', deliver=deliver, enabled=True,
                )
                count = conn.execute('SELECT COUNT(*) FROM shipment_notifications').fetchone()[0]
            self.assertEqual(len(delivered), 1)
            self.assertEqual(first['status'], 'sent')
            self.assertEqual(second['status'], 'duplicate')
            self.assertEqual(count, 1)
            # Restored / disabled notification worker fails closed without clearing ledger
            with sqlite3.connect(db_path) as conn:
                with self.assertRaises(shipment_notifications.NotificationBlocked):
                    shipment_notifications.dispatch_notification(
                        conn, shipment, 'preparing',
                        cutoff_iso='2026-11-26T07:00:00Z', deliver=deliver, enabled=False,
                    )
                self.assertEqual(conn.execute('SELECT COUNT(*) FROM shipment_notifications').fetchone()[0], 1)


if __name__ == '__main__':
    unittest.main()


class ReceiptEquivalenceTests(unittest.TestCase):
    """A re-rendered Woo revision with no business change reuses the first receipt."""

    def event(self, event_id, **changes):
        quote = dict(source_event=event_id, quote_id='q-' + event_id, revision=7, tax_total='0.00')
        event = dict(provider='woocommerce', site_key='danks.store', external_order_id='43', revision=7,
                     event_id=event_id, status='processing', order_intake_mode='reviewed_mapping',
                     channel_tax_evidence=quote, compiled_draft=dict(items=[1], quote=dict(quote)))
        event.update(changes)
        return event

    def test_business_basis_ignores_only_receipt_derived_identity(self):
        from inbox import business_basis

        first, second = self.event('a' * 64), self.event('b' * 64)
        self.assertNotEqual(first, second)
        self.assertEqual(business_basis(first), business_basis(second))
        self.assertNotEqual(business_basis(first), business_basis(self.event('b' * 64, status='on-hold')))
        changed_tax = self.event('b' * 64)
        changed_tax['channel_tax_evidence']['tax_total'] = '1.00'
        self.assertNotEqual(business_basis(first), business_basis(changed_tax))
        self.assertEqual(first['channel_tax_evidence']['source_event'], 'a' * 64)  # input unchanged

    def test_equivalent_receipt_scope(self):
        from inbox import equivalent_receipt

        stored = self.event('a' * 64)
        db = MagicMock()
        db.execute.return_value.fetchall.return_value = [('a' * 64, json.dumps(stored))]
        self.assertEqual(equivalent_receipt(db, self.event('b' * 64)), 'a' * 64)
        params = db.execute.call_args.args[1]
        self.assertEqual(params, ('woocommerce', 'danks.store', '43', 7, 'b' * 64))
        self.assertIsNone(equivalent_receipt(db, self.event('b' * 64, status='completed')))
        db.reset_mock()
        self.assertIsNone(equivalent_receipt(db, self.event('b' * 64, order_intake_mode='unpaid_pilot_pending')))
        self.assertIsNone(equivalent_receipt(db, dict(provider='rootedops_customer', event_id='c')))
        db.execute.assert_not_called()
