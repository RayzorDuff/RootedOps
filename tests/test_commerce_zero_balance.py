"""Synthetic signed Woo order and accounting acceptance cases."""
from decimal import Decimal
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_commerce_order_pilot import fixture, sign, SECRET, SITE
from draft_mapping import compile_draft
from orders import authenticate, normalize_order, OrderReview, woo_source


POLICY = dict(company='Fixture', currency='USD', selling_price_list='USD',
              shipping_item='SHIP', guest_customer='Guest', allow_zero_tax_fixture=True)


class ZeroBalanceTest(unittest.TestCase):
    def setUp(self):
        self.order = fixture()
        self.order.update(status='processing', date_paid_gmt='2026-11-15T21:00:00',
                          date_created_gmt='2026-11-15T21:00:00', prices_include_tax=False,
                          total='0.00', discount_total='12.00',
                          coupon_lines=[dict(code='synthetic', discount='12.00', discount_tax='0.00')])
        self.order['line_items'][0]['total'] = '0.00'

    def normalized(self):
        raw = json.dumps(self.order).encode()
        event_id = authenticate(raw, sign(raw), [SECRET])
        source, identity = woo_source(raw, SITE, event_id)
        return normalize_order(source, identity, mappings={'1': {
            'sku': 'NATIVE-WOO-SYN', 'erp_item_code': 'ITEM', 'ecommerce_id': 1}},
            gateways={'': 'manual_unpaid', 'clover_payments': 'clover'}, pilot_items={'ITEM'},
            reviewed_mapping=True, clover_capture_pilot=True)

    def test_zero_balance_keeps_quantity_and_discount_without_payment(self):
        event = self.normalized()
        self.assertEqual(event['payment_processor'], 'no_payment_required')
        self.assertIsNone(event['processor_payment_id'])
        self.assertEqual(event['reconciliation_status'], 'unverified')
        self.assertEqual(event['commercial']['zero_balance_discount']['total'], '12.00')
        draft, _ = compile_draft(event, POLICY)
        self.assertEqual(draft['items'], [{'item_code': 'ITEM', 'qty': 1, 'rate': '0.00'}])
        self.order.update(status='cancelled', date_modified_gmt='2026-11-16T21:00:00')
        cancelled = self.normalized()
        self.assertEqual(cancelled['commercial_sha256'], event['commercial_sha256'])
        self.assertNotEqual(cancelled['event_id'], event['event_id'])

    def test_free_merchandise_with_paid_shipping_requires_capture(self):
        self.order.update(total='3.00', shipping_total='3.00',
                          shipping_lines=[dict(total='3.00', total_tax='0.00')])
        with self.assertRaisesRegex(OrderReview, 'gateway_review'):
            self.normalized()
        self.order.update(payment_method='clover_payments', transaction_id='synthetic-charge')
        event = self.normalized()
        self.assertEqual(event['payment_processor'], 'clover')
        draft, _ = compile_draft(event, POLICY)
        self.assertEqual([r['rate'] for r in draft['items']], ['0.00', '3.00'])

    def test_partial_discount_preserves_uneven_unit_cents(self):
        self.order.update(total='10.00', discount_total='2.00', payment_method='clover_payments',
                          transaction_id='synthetic-charge')
        self.order['line_items'][0].update(quantity=3, total='10.00')
        draft, _ = compile_draft(self.normalized(), POLICY)
        self.assertEqual(sum(row['qty'] for row in draft['items']), 3)
        self.assertEqual(sum(row['qty'] * Decimal(row['rate']) for row in draft['items']), Decimal('10'))

    def test_existing_exact_rate_keeps_its_draft_representation(self):
        self.order.update(total='15', shipping_total='3', discount_total='0',
                          shipping_lines=[dict(total='3', total_tax='0')],
                          payment_method='clover_payments', transaction_id='synthetic-charge')
        self.order['line_items'][0].update(total='12')
        draft, _ = compile_draft(self.normalized(), POLICY)
        self.assertEqual([row['rate'] for row in draft['items']], ['12', '3'])

    def test_transaction_refund_fee_and_mismatch_fail_closed(self):
        for fields in (dict(transaction_id='external'), dict(refunds=[dict(id=4, total='0.00')]),
                       dict(fee_lines=[{}]), dict(total='-0.01'), dict(discount_total='11.99'),
                       dict(coupon_lines=[])):
            with self.subTest(fields=fields), patch.dict(self.order, fields), self.assertRaises(ValueError):
                self.normalized()

    def test_erp_invoice_requires_full_stock_neutral_zero_balance(self):
        with patch.dict('sys.modules', frappe=SimpleNamespace(whitelist=lambda **kw: lambda f: f)):
            from rootedops_commerce.zero_balance import validate_invoice
        common = dict(docstatus=1, company='Fixture', customer='Guest', currency='USD', grand_total=0)
        row = dict(qty=2, item_code='ITEM', uom='Nos', conversion_factor=1,
                   price_list_rate=9.95, discount_amount=9.95, is_free_item=0)
        order = SimpleNamespace(**common, name='SO', items=[SimpleNamespace(**row, name='line')])
        invoice = SimpleNamespace(**common, outstanding_amount=0, is_return=0, is_pos=0,
                                  update_stock=0, items=[SimpleNamespace(**row, sales_order='SO',
                                  so_detail='line', amount=0, net_amount=0)])
        validate_invoice(order, invoice)
        invoice.items[0].price_list_rate = 1
        with self.assertRaisesRegex(ValueError, 'does not match'):
            validate_invoice(order, invoice)
        invoice.items[0].price_list_rate = 9.95
        invoice.items[0].qty = 1
        with self.assertRaisesRegex(ValueError, 'every order unit'):
            validate_invoice(order, invoice)
        invoice.items[0].qty = 2
        invoice.update_stock = 1
        with self.assertRaisesRegex(ValueError, 'stock-neutral'):
            validate_invoice(order, invoice)
