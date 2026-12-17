"""Comprehensive unit tests for Native WooCommerce Coupon Authorization (RootedOps #267)."""
import copy
from decimal import Decimal
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'integrations' / 'commerce'))
sys.path.insert(0, str(ROOT / 'erpnext' / 'apps' / 'rootedops_commerce'))

import commerce_policy_renewal as renewal  # noqa: E402
from channel_tax import woo_evidence  # noqa: E402
from checkout_tax import KEY_ENV, META, digest, issue, policy_for_paid_order, timestamp  # noqa: E402
from destination_jurisdiction import address_identity, policy_digest  # noqa: E402
from draft_mapping import compile_draft  # noqa: E402
from inbox import deliver_one  # noqa: E402
from orders import OrderReview, normalize_order, reconcile_clover, woo_source  # noqa: E402
from rootedops_commerce.tax_contract import (  # noqa: E402
    channel_policy_for_quote,
    validate_channel_evidence,
    validate_erp_taxes,
)
from test_commerce_guided_decisions import (  # noqa: E402
    BASE_CONFIG,
    CHANNEL_POLICY as GUIDED_CHANNEL_POLICY,
    DRAFT_POLICY as GUIDED_DRAFT_POLICY,
    ITEM_CODE as GUIDED_ITEM,
    InMemoryInbox,
    MAPPINGS as GUIDED_MAPPINGS,
    SITE as GUIDED_SITE,
    make_woo_order,
)

DAY = '2026-12-15'
NOW = timestamp(DAY + 'T12:00:00')
SECRET = 'synthetic-native-coupon-checkout-signing-key'


def _scoped_fixture(*, native=True, blocked_coupons=None, coupon_funding=None, approved_coupons=None):
    address = dict(
        country='US', state='CO', postcode='80202', city='Denver',
        address_1='100 Native Coupon Way', address_2='',
    )
    _, address_ref = address_identity(address)
    dates = dict(valid_from='2026-12-01', valid_through='2026-12-31')
    rate = dict(
        level='state', authority='Colorado State', jurisdiction_id='co-state',
        account_head='CO State Tax Payable', rate_percent='5',
    )
    rule = dict(
        **dates,
        evidence_id='co-native-coupon-test',
        rounding='line',
        shipping_methods=['flat_rate:17', 'free_shipping:1'],
        freight_review_reference='REV-CO-FREIGHT-2026',
        source_references=['CO-REV-2026'],
        retail_delivery_fee=dict(disposition='not_due', review_reference='REV-CO-RDF-2026'),
        rates={'3': rate},
        classes=dict(
            grocery_food={'rate_ids': ['3']},
            shipping={'rate_ids': ['3']},
        ),
    )
    policy = dict(
        **dates,
        version=2,
        prepayment_required=True,
        enabled=True,
        site_key='synthetic.invalid',
        policy_id='native-coupon-v2' if native else 'legacy-coupon-v2',
        merchant_id='MERCH-SYN-COUPON',
        address_basis='shipping',
        shipping_item='FREIGHT',
        item_classes={'FOOD': 'grocery_food', 'FREIGHT': 'shipping'},
        destinations={address_ref: rule},
    )
    if native:
        policy['native_woo_coupons'] = True
        if blocked_coupons is not None:
            policy['blocked_coupons'] = blocked_coupons
        if coupon_funding is not None:
            policy['coupon_funding'] = coupon_funding
        if approved_coupons is not None:
            policy['approved_coupons'] = approved_coupons
    else:
        policy['approved_coupons'] = ['legacy-promo'] if approved_coupons is None else approved_coupons
        policy['coupon_funding'] = {'legacy-promo': 'seller'} if coupon_funding is None else coupon_funding

    config = dict(
        channel_tax_policy=policy,
        mappings={
            '4': dict(erp_item_code='FOOD', sku='SYN-FOOD', ecommerce_id=12),
        },
    )
    draft_policy = dict(
        currency='USD', company='Synthetic', selling_price_list='Synthetic USD',
        guest_customer='Synthetic Guest', shipping_item='FREIGHT',
    )
    order = dict(
        id=7001,
        checkout_nonce='b' * 32,
        status='pending',
        customer_id=0,
        currency='USD',
        date_created_gmt=DAY + 'T11:59:58',
        date_modified_gmt=DAY + 'T11:59:59',
        date_paid_gmt=None,
        shipping=address,
        billing={},
        prices_include_tax=False,
        meta_data=[],
        refunds=[],
        fee_lines=[],
        total='10.50',
        cart_tax='0.40',
        shipping_tax='0.10',
        total_tax='0.50',
        shipping_total='2.00',
        discount_total='2.00',
        discount_tax='0.10',
        coupon_lines=[dict(code='WINTER20', discount='2.00', discount_tax='0.10')],
        line_items=[dict(
            id=1, product_id=4, variation_id=0, sku='SYN-FOOD', quantity=1,
            subtotal='10.00', total='8.00', total_tax='0.40',
            taxes=[dict(id=3, total='0.40')],
        )],
        shipping_lines=[dict(
            id=2, method_id='flat_rate', instance_id=17, total='2.00',
            total_tax='0.10', taxes=[dict(id=3, total='0.10')],
        )],
        tax_lines=[dict(rate_id=3, tax_total='0.40', shipping_tax_total='0.10')],
    )
    return order, config, rule, draft_policy


class NativeWooCouponTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {KEY_ENV: SECRET})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _issue_paid_and_validate(self, order, config, draft_policy, *, payment_method=None, transaction_id=None):
        policy = config['channel_tax_policy']
        proof = issue(json.dumps(order).encode(), config, SECRET, NOW)
        is_zero = Decimal(order['total']) == Decimal('0.00')
        paid = dict(
            copy.deepcopy(order),
            status='processing',
            payment_method='' if is_zero else (payment_method if payment_method is not None else 'clover_payments'),
            transaction_id='' if is_zero else (transaction_id if transaction_id is not None else 'CLV-SYN-7001'),
            date_paid_gmt=DAY + 'T12:00:01',
            meta_data=[*order.get('meta_data', []), dict(key=META, value=json.dumps(proof))],
        )
        _, identity = woo_source(json.dumps(paid).encode(), policy['site_key'], 'webhook-native-test')
        event = normalize_order(
            paid, identity, config['mappings'],
            {'clover_payments': 'clover', '': 'manual_unpaid'},
            reviewed_mapping=True, pilot_items={'FOOD'},
            clover_capture_pilot=True, channel_tax_policy=policy, production=True,
        )
        draft, quote = compile_draft(event, draft_policy)
        taxes = validate_channel_evidence(
            quote, event, draft, policy, policy['item_classes'], checkout_key=SECRET,
        )
        self.assertTrue(validate_erp_taxes(taxes, draft['taxes']))
        return event, draft, quote, taxes

    def test_fixed_cart_coupon_authorized_without_allowlist(self):
        order, config, _, draft_policy = _scoped_fixture(native=True)
        # Fixed $3.00 cart discount on $10.00 subtotal -> $7.00 net, 5% tax = $0.35, shipping $2.00 + $0.10 tax
        order.update(
            total='9.45', cart_tax='0.35', shipping_tax='0.10', total_tax='0.45',
            discount_total='3.00', discount_tax='0.15',
            coupon_lines=[dict(code='FIXED3OFF', discount='3.00', discount_tax='0.15')],
        )
        order['line_items'][0].update(
            subtotal='10.00', total='7.00', total_tax='0.35',
            taxes=[dict(id=3, total='0.35')],
        )
        order['tax_lines'][0].update(tax_total='0.35', shipping_tax_total='0.10')

        event, _, quote, taxes = self._issue_paid_and_validate(order, config, draft_policy)
        self.assertEqual(quote['promotion_codes'], ['FIXED3OFF'])
        self.assertEqual(taxes, [dict(account_head='CO State Tax Payable', tax_amount='0.45')])
        self.assertEqual(event['total'], '9.45')

    def test_percentage_coupon_authorized_without_allowlist(self):
        order, config, _, draft_policy = _scoped_fixture(native=True)
        # 20% off $10.00 = $2.00 discount, net $8.00, 5% tax = $0.40, shipping $2.00 + $0.10 tax
        event, _, quote, taxes = self._issue_paid_and_validate(order, config, draft_policy)
        self.assertEqual(quote['promotion_codes'], ['WINTER20'])
        self.assertEqual(taxes, [dict(account_head='CO State Tax Payable', tax_amount='0.50')])
        self.assertEqual(event['total'], '10.50')

    def test_free_shipping_coupon_authorized_without_allowlist(self):
        order, config, _, draft_policy = _scoped_fixture(native=True)
        order.update(
            total='10.50', cart_tax='0.50', shipping_tax='0.00', total_tax='0.50',
            shipping_total='0.00', discount_total='0.00', discount_tax='0.00',
            coupon_lines=[dict(code='FREESHIP-FALL', discount='0.00', discount_tax='0.00')],
        )
        order['line_items'][0].update(
            subtotal='10.00', total='10.00', total_tax='0.50',
            taxes=[dict(id=3, total='0.50')],
        )
        order['shipping_lines'][0].update(
            method_id='free_shipping', instance_id=1,
            total='0.00', total_tax='0.00', taxes=[],
        )
        order['tax_lines'][0].update(tax_total='0.50', shipping_tax_total='0.00')

        event, _, quote, taxes = self._issue_paid_and_validate(order, config, draft_policy)
        self.assertEqual(quote['promotion_codes'], ['FREESHIP-FALL'])
        self.assertEqual(taxes, [dict(account_head='CO State Tax Payable', tax_amount='0.50')])
        self.assertEqual(event['commercial']['shipping'], '0.00')

    def test_combined_coupons_authorized_and_sorted(self):
        order, config, _, draft_policy = _scoped_fixture(native=True)
        # Combine percentage ($2.00) + fixed-cart ($1.00) + free shipping ($0.00) = $3.00 discount
        order.update(
            total='7.35', cart_tax='0.35', shipping_tax='0.00', total_tax='0.35',
            shipping_total='0.00', discount_total='3.00', discount_tax='0.15',
            coupon_lines=[
                dict(code='PCT20', discount='2.00', discount_tax='0.10'),
                dict(code='BONUS1', discount='1.00', discount_tax='0.05'),
                dict(code='SHIPFREE', discount='0.00', discount_tax='0.00'),
            ],
        )
        order['line_items'][0].update(
            subtotal='10.00', total='7.00', total_tax='0.35',
            taxes=[dict(id=3, total='0.35')],
        )
        order['shipping_lines'][0].update(
            method_id='free_shipping', instance_id=1,
            total='0.00', total_tax='0.00', taxes=[],
        )
        order['tax_lines'][0].update(tax_total='0.35', shipping_tax_total='0.00')

        _, _, quote, taxes = self._issue_paid_and_validate(order, config, draft_policy)
        self.assertEqual(quote['promotion_codes'], ['BONUS1', 'PCT20', 'SHIPFREE'])
        self.assertEqual(taxes, [dict(account_head='CO State Tax Payable', tax_amount='0.35')])

    def test_duplicate_empty_and_mismatched_coupon_totals_rejected(self):
        # 1. Exact duplicate coupon code
        order, config, _, _ = _scoped_fixture(native=True)
        order['coupon_lines'] = [
            dict(code='SAVE10', discount='1.00', discount_tax='0.05'),
            dict(code='SAVE10', discount='1.00', discount_tax='0.05'),
        ]
        with self.assertRaisesRegex(OrderReview, 'promotion_policy_review'):
            issue(json.dumps(order).encode(), config, SECRET, NOW)

        # 2. Case-insensitive / whitespace duplicate coupon code
        order, config, _, _ = _scoped_fixture(native=True)
        order['coupon_lines'] = [
            dict(code='Save10', discount='1.00', discount_tax='0.05'),
            dict(code=' save10 ', discount='1.00', discount_tax='0.05'),
        ]
        with self.assertRaisesRegex(OrderReview, 'promotion_policy_review'):
            issue(json.dumps(order).encode(), config, SECRET, NOW)

        # 3. Empty / whitespace coupon code
        for bad_code in ('', '   ', None):
            order, config, _, _ = _scoped_fixture(native=True)
            order['coupon_lines'] = [dict(code=bad_code, discount='2.00', discount_tax='0.10')]
            with self.subTest(bad_code=bad_code):
                with self.assertRaisesRegex(OrderReview, 'promotion_policy_review'):
                    issue(json.dumps(order).encode(), config, SECRET, NOW)

        # 4. Discount total mismatch
        order, config, _, _ = _scoped_fixture(native=True)
        order['coupon_lines'] = [dict(code='WINTER20', discount='1.99', discount_tax='0.10')]
        with self.assertRaisesRegex(OrderReview, 'promotion_policy_review'):
            issue(json.dumps(order).encode(), config, SECRET, NOW)

        # 5. Discount tax mismatch
        order, config, _, _ = _scoped_fixture(native=True)
        order['coupon_lines'] = [dict(code='WINTER20', discount='2.00', discount_tax='0.09')]
        with self.assertRaisesRegex(OrderReview, 'promotion_policy_review'):
            issue(json.dumps(order).encode(), config, SECRET, NOW)

        # 6. Positive discount_total with empty coupon_lines
        order, config, _, _ = _scoped_fixture(native=True)
        order['coupon_lines'] = []
        with self.assertRaisesRegex(OrderReview, 'promotion_policy_review'):
            issue(json.dumps(order).encode(), config, SECRET, NOW)

    def test_blocked_and_third_party_funded_coupons_rejected_case_insensitively(self):
        # Blocked coupon (case-insensitive)
        order, config, _, draft_policy = _scoped_fixture(
            native=True, blocked_coupons=['Internal-Only'],
        )
        order['coupon_lines'] = [dict(code='internal-only', discount='2.00', discount_tax='0.10')]
        with self.assertRaisesRegex(OrderReview, 'promotion_policy_review'):
            issue(json.dumps(order).encode(), config, SECRET, NOW)

        # Third-party / manufacturer funded coupon (case-insensitive)
        for funding_val in ('manufacturer', 'third_party', 'marketplace', ''):
            order, config, _, draft_policy = _scoped_fixture(
                native=True, coupon_funding={'MFR-REBATE': funding_val},
            )
            order['coupon_lines'] = [dict(code='mfr-rebate', discount='2.00', discount_tax='0.10')]
            with self.subTest(funding=funding_val):
                with self.assertRaisesRegex(OrderReview, 'promotion_policy_review'):
                    issue(json.dumps(order).encode(), config, SECRET, NOW)

        # Explicitly seller-funded coupon in coupon_funding IS allowed (case-insensitive)
        order, config, _, draft_policy = _scoped_fixture(
            native=True, coupon_funding={'winter20': 'seller', 'mfr-rebate': 'manufacturer'},
        )
        order['coupon_lines'] = [dict(code='WINTER20', discount='2.00', discount_tax='0.10')]
        _, _, quote, _ = self._issue_paid_and_validate(order, config, draft_policy)
        self.assertEqual(quote['promotion_codes'], ['WINTER20'])

        # Conflicting case variants in coupon_funding fail closed
        order, config, _, _ = _scoped_fixture(
            native=True, coupon_funding={'WINTER20': 'seller', 'winter20': 'manufacturer'},
        )
        with self.assertRaisesRegex(OrderReview, 'promotion_policy_review'):
            issue(json.dumps(order).encode(), config, SECRET, NOW)

        # Non-scoped free-shipping blocked coupon is ALSO rejected when native_woo_coupons=True
        order, config, _, _ = _scoped_fixture(native=True, blocked_coupons=['blocked-ship'])
        config['channel_tax_policy']['prepayment_required'] = False
        order.update(
            total='10.50', cart_tax='0.50', shipping_tax='0.00', total_tax='0.50',
            shipping_total='0.00', discount_total='0.00', discount_tax='0.00',
            coupon_lines=[dict(code='BLOCKED-SHIP', discount='0.00', discount_tax='0.00')],
        )
        order['line_items'][0].update(total='10.00', total_tax='0.50', taxes=[dict(id=3, total='0.50')])
        order['shipping_lines'][0].update(method_id='free_shipping', instance_id=1, total='0.00', total_tax='0.00', taxes=[])
        order['tax_lines'][0].update(tax_total='0.50', shipping_tax_total='0.00')
        paid = dict(order, status='processing', payment_method='clover_payments', transaction_id='CLV-1', date_paid_gmt=DAY + 'T12:00:01')
        _, identity = woo_source(json.dumps(paid).encode(), config['channel_tax_policy']['site_key'], 'evt-blocked-ship')
        with self.assertRaisesRegex(OrderReview, 'promotion_policy_review'):
            normalize_order(
                paid, identity, config['mappings'],
                {'clover_payments': 'clover', '': 'manual_unpaid'},
                reviewed_mapping=True, pilot_items={'FOOD'}, clover_capture_pilot=True,
                channel_tax_policy=config['channel_tax_policy'], production=True,
            )

    def test_100_percent_merchandise_discount_with_paid_freight_still_requires_clover_capture(self):
        order, config, _, draft_policy = _scoped_fixture(native=True)
        # 100% merchandise discount ($10.00 off), $2.00 shipping + $0.10 shipping tax -> $2.10 grand total
        order.update(
            total='2.10', cart_tax='0.00', shipping_tax='0.10', total_tax='0.10',
            shipping_total='2.00', discount_total='10.00', discount_tax='0.00',
            coupon_lines=[dict(code='MERCH100', discount='10.00', discount_tax='0.00')],
        )
        order['line_items'][0].update(subtotal='10.00', total='0.00', total_tax='0.00', taxes=[])
        order['shipping_lines'][0].update(total='2.00', total_tax='0.10', taxes=[dict(id=3, total='0.10')])
        order['tax_lines'][0].update(tax_total='0.00', shipping_tax_total='0.10')

        # Attempting without Clover payment gateway fails closed with gateway_review
        proof = issue(json.dumps(order).encode(), config, SECRET, NOW)
        unpaid_claim = dict(
            copy.deepcopy(order),
            status='processing',
            payment_method='',
            transaction_id='',
            date_paid_gmt=DAY + 'T12:00:01',
            meta_data=[dict(key=META, value=json.dumps(proof))],
        )
        _, identity = woo_source(json.dumps(unpaid_claim).encode(), config['channel_tax_policy']['site_key'], 'evt-unpaid-freight')
        with self.assertRaisesRegex(OrderReview, 'gateway_review'):
            normalize_order(
                unpaid_claim, identity, config['mappings'],
                {'clover_payments': 'clover', '': 'manual_unpaid'},
                reviewed_mapping=True, pilot_items={'FOOD'}, clover_capture_pilot=True,
                channel_tax_policy=config['channel_tax_policy'], production=True,
            )

        # With Clover payment, it normalizes as clover and requires verified Clover capture evidence
        event, _, quote, taxes = self._issue_paid_and_validate(order, config, draft_policy)
        self.assertEqual(event['payment_processor'], 'clover')
        self.assertEqual(event['reconciliation_status'], 'unverified')
        self.assertEqual(quote['lines'][0]['zero_reason'], 'zero_net_amount')
        self.assertEqual(taxes, [dict(account_head='CO State Tax Payable', tax_amount='0.10')])

        # Clover capture reconciliation rejects non-captured state or mismatched amount
        with self.assertRaisesRegex(ValueError, 'captured'):
            reconcile_clover(event, dict(
                verification='verified_adapter', processor='clover',
                site_key=event['site_key'], external_order_id=event['external_order_id'],
                payment_id='CLV-SYN-7001', currency='USD',
                captured_amount='2.10', refunded_amount='0.00', state='authorized',
            ))
        matched = reconcile_clover(event, dict(
            verification='verified_adapter', processor='clover',
            site_key=event['site_key'], external_order_id=event['external_order_id'],
            payment_id='CLV-SYN-7001', currency='USD',
            captured_amount='2.10', refunded_amount='0.00', state='captured',
        ))
        self.assertEqual(matched['status'], 'matched')
        self.assertEqual(matched['captured_amount'], '2.10')

    def test_zero_balance_native_coupon_still_holds_for_guided_or_policy_review(self):
        # Enable native_woo_coupons with empty approved_coupons/coupon_funding
        native_channel = copy.deepcopy(GUIDED_CHANNEL_POLICY)
        native_channel['native_woo_coupons'] = True
        native_channel['approved_coupons'] = []
        native_channel['coupon_funding'] = {}
        cfg = copy.deepcopy(BASE_CONFIG)
        cfg['channel_tax_policy'] = native_channel

        def run_zero(order_id, coupon_code):
            inbox = InMemoryInbox()
            zero_order = make_woo_order(
                order_id, subtotal='24.00', line_total='0.00', shipping_total='0.00',
                shipping_method='free_shipping', shipping_instance=1,
                coupons=[{'code': coupon_code, 'discount': '24.00', 'discount_tax': '0.00'}],
                payment_method='', transaction_id='',
            )
            key, _ = inbox.add_order(zero_order)
            mp_calls, erp_calls = [], []

            def mp_target(op):
                mp_calls.append(op)
                return {'status': 'applied'}
            mp_target.has_admitted_order = lambda ident: False
            mp_target.link_erp = lambda ev, erp: None

            class StubERP:
                production = True
                mapping_policy = {**GUIDED_DRAFT_POLICY, 'routine': True, 'gift_only': False}

                def mapped_draft(self, event):
                    return compile_draft(event, GUIDED_DRAFT_POLICY)

                def validate_production(self, event):
                    return True

                def __call__(self, event, mp_receipt):
                    erp_calls.append(event)
                    return {'status': 'staged'}

            pilot_cfg = {
                'mappings': GUIDED_MAPPINGS,
                'gateways': {'clover_payments': 'clover', '': 'manual_unpaid'},
                'pilot_items': frozenset([GUIDED_ITEM]),
                'reviewed_mapping': True,
                'clover_capture_pilot': True,
                'production': True,
                'channel_tax_policy': native_channel,
                'guided_config': cfg,
            }
            deliver_one(inbox, mp_target, StubERP(), site=GUIDED_SITE, order_id=str(order_id), pilot_configs={GUIDED_SITE: pilot_cfg})
            return mp_calls, erp_calls, inbox.order_status(key)[0]['last_error']

        # 1. Owner gift coupon still holds for owner_distribution_decision_required (never auto-admits)
        mp_calls, erp_calls, err = run_zero(801, 'ownergift')
        self.assertEqual((len(mp_calls), len(erp_calls)), (0, 0))
        self.assertEqual(err, 'owner_distribution_decision_required')

        # 2. Promotional gift coupon still holds for promotional_distribution_decision_required
        mp_calls, erp_calls, err = run_zero(802, 'promogift')
        self.assertEqual((len(mp_calls), len(erp_calls)), (0, 0))
        self.assertEqual(err, 'promotional_distribution_decision_required')

        # 3. Arbitrary un-enrolled Woo 100% coupon holds with zero_balance_policy_review (never auto-admits!)
        mp_calls, erp_calls, err = run_zero(803, 'ANY-WOO-100-OFF')
        self.assertEqual((len(mp_calls), len(erp_calls)), (0, 0))
        self.assertEqual(err, 'zero_balance_policy_review')

    def test_erp_validate_channel_evidence_parity_and_fail_closed(self):
        # Verify ERP validate_channel_evidence honors native_woo_coupons and fails closed
        # on blocked, third-party-funded, duplicate, or empty promotion codes (both scoped and non-scoped).
        order, config, _, draft_policy = _scoped_fixture(native=True)
        event, draft, quote, _ = self._issue_paid_and_validate(order, config, draft_policy)
        policy = config['channel_tax_policy']

        def rebind_quote_with_policy(base_quote, mut_policy, mut_codes=None):
            import hmac
            q = copy.deepcopy(base_quote)
            if mut_codes is not None:
                q['promotion_codes'] = mut_codes
            p_digest = policy_digest(mut_policy)
            q['policy_sha256'] = p_digest
            if mut_policy.get('prepayment_required') is True:
                excluded = {
                    'quote_id', 'prepayment', 'revision', 'source_event',
                    'payment_reference', 'paid_at_gmt', 'promotion_digest',
                }
                basis = {k: v for k, v in q.items() if k not in excluded}
                proof = dict(q['prepayment']['proof'], policy_sha256=p_digest, determination_sha256=digest(basis))
                sig = hmac.digest(SECRET.encode(), json.dumps(proof, sort_keys=True, separators=(',', ':')).encode(), 'sha256').hex()
                q['prepayment'] = {'proof': proof, 'signature': sig}
            else:
                q.pop('prepayment', None)
            q['quote_id'] = digest({k: v for k, v in q.items() if k != 'quote_id'})
            return q

        # Scoped: blocked code fails closed in ERP validate_channel_evidence
        blocked_policy = dict(policy, blocked_coupons=['winter20'])
        q_blocked = rebind_quote_with_policy(quote, blocked_policy)
        with self.assertRaisesRegex(ValueError, 'pre-payment proof'):
            validate_channel_evidence(q_blocked, event, draft, blocked_policy, blocked_policy['item_classes'], checkout_key=SECRET)

        # Scoped: non-seller-funded code fails closed in ERP validate_channel_evidence
        mfr_policy = dict(policy, coupon_funding={'Winter20': 'manufacturer'})
        q_mfr = rebind_quote_with_policy(quote, mfr_policy)
        with self.assertRaisesRegex(ValueError, 'pre-payment proof'):
            validate_channel_evidence(q_mfr, event, draft, mfr_policy, mfr_policy['item_classes'], checkout_key=SECRET)

        # Scoped: duplicate case-insensitive promotion codes fail closed in ERP
        q_dup = rebind_quote_with_policy(quote, policy, mut_codes=['WINTER20', 'winter20'])
        with self.assertRaisesRegex(ValueError, 'pre-payment proof'):
            validate_channel_evidence(q_dup, event, draft, policy, policy['item_classes'], checkout_key=SECRET)

        # Scoped: empty promotion code fails closed in ERP
        q_empty = rebind_quote_with_policy(quote, policy, mut_codes=['   '])
        with self.assertRaisesRegex(ValueError, 'pre-payment proof'):
            validate_channel_evidence(q_empty, event, draft, policy, policy['item_classes'], checkout_key=SECRET)

        # Non-scoped: native_woo_coupons=True also fails closed on blocked/non-seller codes in ERP
        non_scoped_policy = dict(policy, prepayment_required=False, blocked_coupons=['WINTER20'])
        q_non_scoped = rebind_quote_with_policy(quote, non_scoped_policy)
        with self.assertRaisesRegex(ValueError, 'coupon evidence'):
            validate_channel_evidence(q_non_scoped, event, draft, non_scoped_policy, non_scoped_policy['item_classes'])

        # Non-scoped: un-enrolled seller-funded code passes ERP validate_channel_evidence
        non_scoped_ok = dict(policy, prepayment_required=False)
        q_non_scoped_ok = rebind_quote_with_policy(quote, non_scoped_ok)
        taxes = validate_channel_evidence(q_non_scoped_ok, event, draft, non_scoped_ok, non_scoped_ok['item_classes'])
        self.assertEqual(taxes, [dict(account_head='CO State Tax Payable', tax_amount='0.50')])

    def test_legacy_allowlist_backward_compatibility_and_digest_stability(self):
        order, config, _, draft_policy = _scoped_fixture(native=False)
        legacy_policy = config['channel_tax_policy']
        self.assertNotIn('native_woo_coupons', legacy_policy)

        # Digest of legacy policy matches canonical JSON sha256 identically (untouched schema)
        expected_digest = digest(legacy_policy)
        self.assertEqual(policy_digest(legacy_policy), expected_digest)

        # Un-enrolled coupon is STILL rejected when native_woo_coupons is absent
        with self.assertRaisesRegex(OrderReview, 'promotion_policy_review'):
            issue(json.dumps(order).encode(), config, SECRET, NOW)

        # Explicit native_woo_coupons=False also preserves legacy allowlist rejection
        config_false = copy.deepcopy(config)
        config_false['channel_tax_policy']['native_woo_coupons'] = False
        with self.assertRaisesRegex(OrderReview, 'promotion_policy_review'):
            issue(json.dumps(order).encode(), config_false, SECRET, NOW)

        # Enrolled legacy coupon with seller funding succeeds
        order['coupon_lines'] = [dict(code='legacy-promo', discount='2.00', discount_tax='0.10')]
        _, _, quote, taxes = self._issue_paid_and_validate(order, config, draft_policy)
        self.assertEqual(quote['promotion_codes'], ['legacy-promo'])
        self.assertEqual(quote['policy_sha256'], expected_digest)
        self.assertEqual(taxes, [dict(account_head='CO State Tax Payable', tax_amount='0.50')])

        # Missing seller funding on legacy policy fails in both checkout and ERP
        config['channel_tax_policy']['coupon_funding'] = {}
        with self.assertRaisesRegex(OrderReview, 'promotion_policy_review'):
            issue(json.dumps(order).encode(), config, SECRET, NOW)

        # Non-boolean native_woo_coupons fails closed with configuration review
        bad_flag = copy.deepcopy(config)
        bad_flag['channel_tax_policy']['native_woo_coupons'] = 'true'
        with self.assertRaisesRegex(OrderReview, 'channel_tax_configuration_review'):
            issue(json.dumps(order).encode(), bad_flag, SECRET, NOW)

    def test_historical_policy_lookup_for_legacy_and_renewed_native_coupon_policies(self):
        # 1. Paid order signed under legacy allowlist policy still validates via *_history
        #    after active policy switches to native_woo_coupons=True, and preserves legacy digest.
        legacy_order, legacy_cfg, _, draft_policy = _scoped_fixture(native=False)
        legacy_order['coupon_lines'] = [dict(code='legacy-promo', discount='2.00', discount_tax='0.10')]
        legacy_policy = legacy_cfg['channel_tax_policy']
        legacy_digest = policy_digest(legacy_policy)

        proof = issue(json.dumps(legacy_order).encode(), legacy_cfg, SECRET, NOW)
        paid_legacy = dict(
            copy.deepcopy(legacy_order),
            status='processing',
            payment_method='clover_payments',
            transaction_id='CLV-HIST-LEGACY-1',
            date_paid_gmt=DAY + 'T12:00:01',
            meta_data=[dict(key=META, value=json.dumps(proof))],
        )

        _, active_native_cfg, _, _ = _scoped_fixture(native=True)
        active_native_policy = active_native_cfg['channel_tax_policy']
        self.assertNotEqual(policy_digest(active_native_policy), legacy_digest)
        history = {legacy_digest: copy.deepcopy(legacy_policy)}

        selected_worker = policy_for_paid_order(paid_legacy, active_native_policy, history)
        self.assertEqual(policy_digest(selected_worker), legacy_digest)

        _, identity = woo_source(json.dumps(paid_legacy).encode(), active_native_policy['site_key'], 'evt-hist-legacy')
        event = normalize_order(
            paid_legacy, identity, legacy_cfg['mappings'],
            {'clover_payments': 'clover', '': 'manual_unpaid'},
            reviewed_mapping=True, pilot_items={'FOOD'}, clover_capture_pilot=True,
            channel_tax_policy=active_native_policy, channel_tax_policy_history=history,
            production=True,
        )
        draft, quote = compile_draft(event, draft_policy)
        self.assertEqual(quote['policy_sha256'], legacy_digest)
        selected_erp = channel_policy_for_quote(quote, active_native_policy, history)
        self.assertEqual(policy_digest(selected_erp), legacy_digest)
        taxes = validate_channel_evidence(
            quote, event, draft, selected_erp, selected_erp['item_classes'], checkout_key=SECRET,
        )
        self.assertTrue(validate_erp_taxes(taxes, draft['taxes']))

        # 2. Paid order signed under a 2026 native_woo_coupons=True policy validates end-to-end
        #    via the history entry automatically archived by commerce_policy_renewal.build_staged_renewal!
        native_order, native_cfg, _, draft_policy = _scoped_fixture(native=True)
        native_policy_2026 = native_cfg['channel_tax_policy']
        native_digest_2026 = policy_digest(native_policy_2026)

        native_proof = issue(json.dumps(native_order).encode(), native_cfg, SECRET, NOW)
        paid_native = dict(
            copy.deepcopy(native_order),
            status='processing',
            payment_method='clover_payments',
            transaction_id='CLV-HIST-NATIVE-1',
            date_paid_gmt=DAY + 'T12:00:01',
            meta_data=[dict(key=META, value=json.dumps(native_proof))],
        )

        renewed_cfg, _ = renewal.build_staged_renewal(
            native_cfg,
            new_tax_policy_id='native-coupon-2027-v1',
            tax_valid_from='2027-01-01',
            tax_valid_through='2027-12-31',
            tax_review_reference='REV-TAX-2027',
            destination_review_reference='REV-DEST-2027',
            rdf_review_reference='REV-CO-RDF-2027-CLOSE',
        )
        renewed_policy = renewed_cfg['channel_tax_policy']
        renewed_history = renewed_cfg['channel_tax_policy_history']
        self.assertIn(native_digest_2026, renewed_history)

        _, identity_n = woo_source(json.dumps(paid_native).encode(), renewed_policy['site_key'], 'evt-hist-native')
        event_n = normalize_order(
            paid_native, identity_n, renewed_cfg['mappings'],
            {'clover_payments': 'clover', '': 'manual_unpaid'},
            reviewed_mapping=True, pilot_items={'FOOD'}, clover_capture_pilot=True,
            channel_tax_policy=renewed_policy, channel_tax_policy_history=renewed_history,
            production=True,
        )
        draft_n, quote_n = compile_draft(event_n, draft_policy)
        self.assertEqual(quote_n['policy_sha256'], native_digest_2026)
        erp_policy_n = channel_policy_for_quote(quote_n, renewed_policy, renewed_history)
        taxes_n = validate_channel_evidence(
            quote_n, event_n, draft_n, erp_policy_n, erp_policy_n['item_classes'], checkout_key=SECRET,
        )
        self.assertEqual(taxes_n, [dict(account_head='CO State Tax Payable', tax_amount='0.50')])

    def test_combined_coupons_with_unsupported_funding_or_tampered_checkout_proof_fail_closed(self):
        # 1. Combined fixed + percentage + free shipping rejects whole order if ANY coupon is third-party funded
        order, config, _, draft_policy = _scoped_fixture(
            native=True,
            coupon_funding={'pct20': 'seller', 'shipfree': 'seller', 'bonus1': 'third_party'},
        )
        order.update(
            total='7.35', cart_tax='0.35', shipping_tax='0.00', total_tax='0.35',
            shipping_total='0.00', discount_total='3.00', discount_tax='0.15',
            coupon_lines=[
                dict(code='PCT20', discount='2.00', discount_tax='0.10'),
                dict(code='BONUS1', discount='1.00', discount_tax='0.05'),
                dict(code='SHIPFREE', discount='0.00', discount_tax='0.00'),
            ],
        )
        order['line_items'][0].update(subtotal='10.00', total='7.00', total_tax='0.35', taxes=[dict(id=3, total='0.35')])
        order['shipping_lines'][0].update(method_id='free_shipping', instance_id=1, total='0.00', total_tax='0.00', taxes=[])
        order['tax_lines'][0].update(tax_total='0.35', shipping_tax_total='0.00')

        with self.assertRaisesRegex(OrderReview, 'promotion_policy_review'):
            issue(json.dumps(order).encode(), config, SECRET, NOW)

        # 2. Combined coupons with one blocked coupon also fails closed
        order_blk, cfg_blk, _, _ = _scoped_fixture(native=True, blocked_coupons=['bonus1'])
        order_blk.update(
            total='7.35', cart_tax='0.35', shipping_tax='0.00', total_tax='0.35',
            shipping_total='0.00', discount_total='3.00', discount_tax='0.15',
            coupon_lines=copy.deepcopy(order['coupon_lines']),
        )
        order_blk['line_items'][0].update(subtotal='10.00', total='7.00', total_tax='0.35', taxes=[dict(id=3, total='0.35')])
        order_blk['shipping_lines'][0].update(method_id='free_shipping', instance_id=1, total='0.00', total_tax='0.00', taxes=[])
        order_blk['tax_lines'][0].update(tax_total='0.35', shipping_tax_total='0.00')
        with self.assertRaisesRegex(OrderReview, 'promotion_policy_review'):
            issue(json.dumps(order_blk).encode(), cfg_blk, SECRET, NOW)

        # 3. Tampering with coupon code in paid webhook after checkout proof was signed fails closed!
        clean_order, clean_cfg, _, draft_policy = _scoped_fixture(native=True)
        signed_proof = issue(json.dumps(clean_order).encode(), clean_cfg, SECRET, NOW)
        tampered_paid = dict(
            copy.deepcopy(clean_order),
            status='processing',
            payment_method='clover_payments',
            transaction_id='CLV-TAMPER-1',
            date_paid_gmt=DAY + 'T12:00:01',
            coupon_lines=[dict(code='SWAPPED20', discount='2.00', discount_tax='0.10')],
            meta_data=[dict(key=META, value=json.dumps(signed_proof))],
        )
        _, identity = woo_source(json.dumps(tampered_paid).encode(), clean_cfg['channel_tax_policy']['site_key'], 'evt-tamper')
        with self.assertRaisesRegex(OrderReview, 'tax_evidence_unavailable'):
            normalize_order(
                tampered_paid, identity, clean_cfg['mappings'],
                {'clover_payments': 'clover', '': 'manual_unpaid'},
                reviewed_mapping=True, pilot_items={'FOOD'}, clover_capture_pilot=True,
                channel_tax_policy=clean_cfg['channel_tax_policy'], production=True,
            )

        # 4. ERP validate_channel_evidence rejects malformed blocked_coupons / coupon_funding / non-string funding
        event, draft, quote, _ = self._issue_paid_and_validate(clean_order, clean_cfg, draft_policy)
        for bad_override in (
            {'blocked_coupons': 'WINTER20'},
            {'coupon_funding': ['WINTER20']},
            {'coupon_funding': {'WINTER20': None}},
            {'coupon_funding': {'WINTER20': 123}},
        ):
            mut_policy = dict(clean_cfg['channel_tax_policy'], **bad_override)
            with self.subTest(bad_override=bad_override):
                with self.assertRaises(ValueError):
                    validate_channel_evidence(
                        quote, event, draft, mut_policy, mut_policy['item_classes'], checkout_key=SECRET,
                    )


if __name__ == '__main__':
    unittest.main()
