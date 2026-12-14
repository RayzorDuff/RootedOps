"""Mandatory Release B commercial acceptance matrix tests (Cases A, B, C, and Zero-Balance).

Verifies exact commercial, discount, shipping, tax, ERP native pricing, and payment
reconciliation behavior for:
- Case A: Paid merchandise, free shipping (free-shipping coupon)
- Case B: Free merchandise (100% merchandise coupon), paid shipping
- Case C: Paid merchandise and paid shipping (ordinary website order)
- Zero-balance: Fully discounted order (no Payment Entry fabricated)
- Regression guards: partial discounts, refunds, stale payment evidence, unapproved coupons.
"""
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations' / 'commerce'))
sys.path.insert(0, str(ROOT / 'erpnext' / 'apps' / 'rootedops_commerce'))

from channel_tax import woo_evidence  # noqa: E402
from destination_jurisdiction import address_identity  # noqa: E402
from draft_mapping import compile_draft  # noqa: E402
from orders import OrderReview, normalize_order, reconcile_clover  # noqa: E402
from rootedops_commerce import native_pricing  # noqa: E402
from rootedops_commerce.tax_contract import validate_channel_evidence  # noqa: E402

SITE = 'danks.store'
SHIPPING_ITEM = 'SHIPPING-USPS'
ITEM_CODE = 'DRIED-LM-1OZ'
MAPPINGS = {
    '101': dict(product_id=101, sku='LM-1OZ', erp_item_code=ITEM_CODE, ecommerce_id=62, enabled=True),
}
GATEWAYS = {'clover_payments': 'clover', '': 'manual_unpaid'}
SHIPPING_ADDR = dict(
    first_name='Synthetic', last_name='Recipient',
    address_1='100 Example Ave', address_2='',
    city='Austin', state='TX', postcode='78701', country='US',
)
_, ADDR_REF = address_identity(SHIPPING_ADDR)

CHANNEL_POLICY = dict(
    version=2,
    enabled=True,
    site_key=SITE,
    policy_id='rel-b-matrix-v2',
    merchant_id='MERCH-SYNTHETIC',
    address_basis='shipping',
    prepayment_required=False,
    valid_from='2026-12-01',
    valid_through='2026-12-31',
    shipping_item=SHIPPING_ITEM,
    approved_coupons=['FREESHIP', 'FREEGIFT100', 'GIFTALLZERO', 'HALF50'],
    coupon_funding={
        'FREESHIP': 'seller',
        'FREEGIFT100': 'seller',
        'GIFTALLZERO': 'seller',
        'HALF50': 'seller',
    },
    item_classes={ITEM_CODE: 'grocery_food', SHIPPING_ITEM: 'shipping'},
    destinations={
        ADDR_REF: dict(
            evidence_id='tx-no-collection-2026',
            valid_from='2026-12-01',
            valid_through='2026-12-31',
            shipping_methods=['free_shipping:1', 'flat_rate:2'],
            rounding='line',
            retail_delivery_fee=dict(disposition='not_due', review_reference='REV-TX-RDF'),
            freight_review_reference='REV-TX-FREIGHT',
            source_references=['TX-NEXUS-REVIEW-2026'],
            rates={},
            classes={
                'grocery_food': dict(rate_ids=[], zero_reason='no_collection_obligation'),
                'shipping': dict(rate_ids=[], zero_reason='no_collection_obligation'),
            },
        ),
    },
)

DRAFT_POLICY = dict(
    company='Dank Mushrooms LLC',
    currency='USD',
    selling_price_list='Standard Selling',
    guest_customer='Web Guest',
    shipping_item=SHIPPING_ITEM,
)


def make_order(order_id, *, line_subtotal, line_total, shipping_total, shipping_method,
               shipping_instance, coupons, payment_method, transaction_id, refunds=None):
    subtotal_d = Decimal(line_subtotal)
    total_d = Decimal(line_total)
    ship_d = Decimal(shipping_total)
    discount_d = subtotal_d - total_d
    grand_d = total_d + ship_d
    return dict(
        id=order_id,
        number=str(order_id),
        status='processing',
        currency='USD',
        prices_include_tax=False,
        date_created_gmt='2026-12-14T15:00:00',
        date_modified_gmt='2026-12-14T15:01:00',
        date_paid_gmt='2026-12-14T15:01:00' if grand_d > 0 else '',
        customer_id=0,
        payment_method=payment_method,
        transaction_id=transaction_id,
        discount_total=format(discount_d, '.2f'),
        discount_tax='0.00',
        shipping_total=format(ship_d, '.2f'),
        shipping_tax='0.00',
        cart_tax='0.00',
        total_tax='0.00',
        total=format(grand_d, '.2f'),
        shipping=SHIPPING_ADDR,
        billing=SHIPPING_ADDR,
        line_items=[dict(
            id=5001, product_id=101, variation_id=0, sku='LM-1OZ',
            name='Dried Lions Mane 1 oz', quantity=1,
            subtotal=format(subtotal_d, '.2f'), total=format(total_d, '.2f'),
            subtotal_tax='0.00', total_tax='0.00', taxes=[],
        )],
        shipping_lines=[dict(
            id=6001, method_id=shipping_method, instance_id=shipping_instance,
            method_title='USPS Ground Advantage' if ship_d > 0 else 'Free Shipping',
            total=format(ship_d, '.2f'), total_tax='0.00', taxes=[],
        )],
        coupon_lines=coupons,
        fee_lines=[],
        tax_lines=[],
        refunds=refunds or [],
        meta_data=[],
    )


def normalize_and_price(order, *, production=True):
    identity = dict(
        provider='woocommerce', site_key=SITE, external_order_id=str(order['id']),
        event_id=hashlib.sha256(json.dumps(order, sort_keys=True).encode()).hexdigest(),
        revision=1797260460,
    )
    event = normalize_order(
        order, identity, MAPPINGS, GATEWAYS,
        pilot_items=frozenset([ITEM_CODE]),
        reviewed_mapping=True, clover_capture_pilot=True,
        production=production, channel_tax_policy=CHANNEL_POLICY,
    )
    draft, quote = compile_draft(event, DRAFT_POLICY)
    rows = native_pricing.item_rows(draft, event)
    taxes = validate_channel_evidence(
        quote, event, draft, CHANNEL_POLICY, CHANNEL_POLICY['item_classes'],
    )
    return event, draft, quote, rows, taxes


class ReleaseBAcceptanceMatrixTests(unittest.TestCase):
    def test_case_a_paid_merchandise_free_shipping_coupon(self):
        order = make_order(
            9501, line_subtotal='25.00', line_total='25.00',
            shipping_total='0.00', shipping_method='free_shipping', shipping_instance='1',
            coupons=[dict(code='FREESHIP', discount='0.00', discount_tax='0.00')],
            payment_method='clover_payments', transaction_id='CLV-CASE-A',
        )
        event, draft, quote, rows, taxes = normalize_and_price(order)
        self.assertEqual(event['payment_processor'], 'clover')
        self.assertEqual(event['total'], '25.00')
        self.assertEqual(event['commercial']['shipping'], '0.00')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['price_list_rate'], '25.00')
        self.assertEqual(rows[0]['rate'], '25.00')
        self.assertEqual(rows[0]['discount_amount'], '0.00')
        self.assertEqual(taxes, [])
        match = reconcile_clover(event, dict(
            verification='verified_adapter', processor='clover', site_key=SITE,
            external_order_id='9501', payment_id='CLV-CASE-A', currency='USD',
            captured_amount='25.00', refunded_amount='0.00', state='captured',
        ))
        self.assertEqual(match['captured_amount'], '25.00')

    def test_case_b_free_merchandise_paid_shipping_retains_original_price_and_full_discount(self):
        order = make_order(
            9502, line_subtotal='25.00', line_total='0.00',
            shipping_total='8.95', shipping_method='flat_rate', shipping_instance='2',
            coupons=[dict(code='FREEGIFT100', discount='25.00', discount_tax='0.00')],
            payment_method='clover_payments', transaction_id='CLV-CASE-B',
        )
        # Verify BOTH production=True AND production=False (Test3 staging) retain line_subtotals!
        for prod_flag in (True, False):
            with self.subTest(production=prod_flag):
                event, draft, quote, rows, taxes = normalize_and_price(order, production=prod_flag)
                self.assertEqual(event['payment_processor'], 'clover')
                self.assertEqual(event['total'], '8.95')
                self.assertEqual(event['commercial']['shipping'], '8.95')
                self.assertEqual(len(rows), 2)
                merch, ship = rows
                self.assertEqual(merch['item_code'], ITEM_CODE)
                self.assertEqual(merch['price_list_rate'], '25.00')
                self.assertEqual(merch['discount_amount'], '25.00')
                self.assertEqual(merch['discount_percentage'], 100)
                self.assertEqual(merch['rate'], '0.00')
                self.assertEqual(ship['item_code'], SHIPPING_ITEM)
                self.assertEqual(ship['rate'], '8.95')
                self.assertEqual(taxes, [])
                match = reconcile_clover(event, dict(
                    verification='verified_adapter', processor='clover', site_key=SITE,
                    external_order_id='9502', payment_id='CLV-CASE-B', currency='USD',
                    captured_amount='8.95', refunded_amount='0.00', state='captured',
                ))
                self.assertEqual(match['captured_amount'], '8.95')

    def test_case_c_paid_merchandise_and_paid_shipping(self):
        order = make_order(
            9503, line_subtotal='25.00', line_total='25.00',
            shipping_total='8.95', shipping_method='flat_rate', shipping_instance='2',
            coupons=[],
            payment_method='clover_payments', transaction_id='CLV-CASE-C',
        )
        event, draft, quote, rows, taxes = normalize_and_price(order)
        self.assertEqual(event['payment_processor'], 'clover')
        self.assertEqual(event['total'], '33.95')
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['rate'], '25.00')
        self.assertEqual(rows[1]['rate'], '8.95')
        match = reconcile_clover(event, dict(
            verification='verified_adapter', processor='clover', site_key=SITE,
            external_order_id='9503', payment_id='CLV-CASE-C', currency='USD',
            captured_amount='33.95', refunded_amount='0.00', state='captured',
        ))
        self.assertEqual(match['captured_amount'], '33.95')

    def test_zero_balance_regression_no_payment_required_and_full_discount_retained(self):
        order = make_order(
            9504, line_subtotal='25.00', line_total='0.00',
            shipping_total='0.00', shipping_method='free_shipping', shipping_instance='1',
            coupons=[dict(code='GIFTALLZERO', discount='25.00', discount_tax='0.00')],
            payment_method='', transaction_id='',
        )
        event, draft, quote, rows, taxes = normalize_and_price(order)
        self.assertEqual(event['payment_processor'], 'no_payment_required')
        self.assertIsNone(event['processor_payment_id'])
        self.assertEqual(event['total'], '0.00')
        self.assertEqual(rows[0]['price_list_rate'], '25.00')
        self.assertEqual(rows[0]['discount_amount'], '25.00')
        self.assertEqual(rows[0]['rate'], '0.00')

    def test_partial_discount_refund_unapproved_coupon_and_stale_payment_guards(self):
        # Partial discount (50% off merchandise + paid shipping)
        partial = make_order(
            9505, line_subtotal='25.00', line_total='12.50',
            shipping_total='8.95', shipping_method='flat_rate', shipping_instance='2',
            coupons=[dict(code='HALF50', discount='12.50', discount_tax='0.00')],
            payment_method='clover_payments', transaction_id='CLV-PARTIAL',
        )
        event, _, _, rows, _ = normalize_and_price(partial)
        self.assertEqual(rows[0]['price_list_rate'], '25.00')
        self.assertEqual(rows[0]['discount_amount'], '12.50')
        self.assertEqual(rows[0]['rate'], '12.50')

        # Stale / mismatched Clover payment evidence is rejected
        with self.assertRaisesRegex(ValueError, 'amount mismatch'):
            reconcile_clover(event, dict(
                verification='verified_adapter', processor='clover', site_key=SITE,
                external_order_id='9505', payment_id='CLV-PARTIAL', currency='USD',
                captured_amount='25.00', refunded_amount='0.00', state='captured',
            ))

        # Unapproved coupon fails closed into promotion_policy_review
        bad_coupon = make_order(
            9506, line_subtotal='25.00', line_total='0.00',
            shipping_total='8.95', shipping_method='flat_rate', shipping_instance='2',
            coupons=[dict(code='UNAPPROVED', discount='25.00', discount_tax='0.00')],
            payment_method='clover_payments', transaction_id='CLV-BAD',
        )
        with self.assertRaises(OrderReview) as ctx:
            normalize_and_price(bad_coupon)
        self.assertEqual(ctx.exception.code, 'promotion_policy_review')

        # Order with refund fails closed
        refunded = make_order(
            9507, line_subtotal='25.00', line_total='25.00',
            shipping_total='8.95', shipping_method='flat_rate', shipping_instance='2',
            coupons=[], payment_method='clover_payments', transaction_id='CLV-REF',
            refunds=[dict(id=801, total='-5.00')],
        )
        with self.assertRaises(OrderReview):
            normalize_and_price(refunded)


if __name__ == '__main__':
    unittest.main()
