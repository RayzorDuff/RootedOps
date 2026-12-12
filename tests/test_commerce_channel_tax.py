import copy
import hashlib
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
sys.path.insert(0, str(ROOT / 'erpnext/apps/rootedops_commerce'))

from channel_tax import woo_evidence
from draft_mapping import compile_draft
from orders import OrderReview
from rootedops_commerce.tax_contract import validate_channel_evidence, validate_erp_taxes


class ChannelTaxTests(unittest.TestCase):
    def setUp(self):
        self.address = dict(country='US', state='CO', postcode='00000', city='Synthetic',
                            address_1='10 Example Rd', address_2='')
        address_ref = hashlib.sha256(json.dumps([value.upper() for value in self.address.values()]).encode()).hexdigest()
        dates = dict(valid_from='2026-01-01', valid_through='2026-12-31')
        rate = dict(level='municipal', authority='Synthetic city', jurisdiction_id='synthetic-city',
                    account_head='Synthetic Tax Payable')
        self.rule = dict(**dates, evidence_id='synthetic-address-resolution', shipping_methods=['flat_rate'],
                         classes={'grocery_food': dict(rate_ids=['1']), 'shipping': dict(rate_ids=['1'])},
                         rates={'1': rate})
        self.policy = dict(**dates, version=1, enabled=True, policy_id='synthetic-v1', site_key='fixture',
                           address_basis='shipping', shipping_item='FREIGHT',
                           item_classes={'FOOD': 'grocery_food'}, destinations={address_ref: self.rule},
                           approved_coupons=['synthetic-promo'])
        self.order = dict(shipping=self.address, prices_include_tax=False, cart_tax='0.35', shipping_tax='0.10',
                          total_tax='0.45', discount_total='2.00', discount_tax='0.10',
                          coupon_lines=[dict(code='synthetic-promo', discount='2.00', discount_tax='0.10')],
                          line_items=[dict(id=1, subtotal='9.00', total='7.00', total_tax='0.35',
                                           taxes=[dict(id=1, total='0.35')])],
                          shipping_lines=[dict(id=2, method_id='flat_rate', total='2.00', total_tax='0.10',
                                               taxes=[dict(id=1, total='0.10')])],
                          tax_lines=[dict(rate_id=1, tax_total='0.35', shipping_tax_total='0.10')])
        self.event = dict(site_key='fixture', external_order_id='42', revision=20, event_id='a' * 64,
                          currency='USD', total='9.45', external_customer_id=None,
                          processor_payment_id='synthetic-payment', refunds=[],
                          lines=[dict(line_id='1', erp_item_code='FOOD', quantity=3)],
                          commercial=dict(order_date='2026-12-12', destination='destination-fixture', shipping='2.00',
                                          tax='0.45', line_totals={'1': '7.00'}))

    def test_channel_components_survive_fractional_unit_split_and_freight(self):
        evidence = woo_evidence(self.order, self.event, self.policy)
        self.event['channel_tax_evidence'] = evidence
        draft, quote = compile_draft(self.event, dict(currency='USD', company='Synthetic',
            selling_price_list='Synthetic USD', shipping_item='FREIGHT', guest_customer='Synthetic Guest'))
        self.assertEqual(len(draft['items']), 3)
        expected = validate_channel_evidence(quote, self.event, draft, self.policy, self.policy['item_classes'])
        self.assertEqual(expected, [dict(account_head='Synthetic Tax Payable', tax_amount='0.45')])
        self.assertTrue(validate_erp_taxes(expected, draft['taxes']))
        with self.assertRaisesRegex(ValueError, 'outside'):
            validate_channel_evidence(quote, dict(self.event, revision=21), draft, self.policy, self.policy['item_classes'])
        with self.assertRaisesRegex(ValueError, 'outside'):
            validate_channel_evidence(quote, self.event, draft, dict(self.policy, policy_id='new'), self.policy['item_classes'])

    def test_same_zip_and_total_cannot_substitute_for_reviewed_address_and_allocation(self):
        order = copy.deepcopy(self.order)
        order['shipping']['address_1'] = '11 Example Rd'
        with self.assertRaisesRegex(OrderReview, 'channel_tax_review'):
            woo_evidence(order, self.event, self.policy)
        order = copy.deepcopy(self.order)
        order['tax_lines'][0]['shipping_tax_total'] = '0.09'
        with self.assertRaisesRegex(OrderReview, 'channel_tax_review'):
            woo_evidence(order, self.event, self.policy)

    def test_missing_rate_and_unapproved_promotion_fail_closed(self):
        order = copy.deepcopy(self.order)
        order['line_items'][0].update(taxes=[], total_tax='0.00')
        with self.assertRaisesRegex(OrderReview, 'channel_tax_review'):
            woo_evidence(order, self.event, self.policy)
        order = copy.deepcopy(self.order)
        order['coupon_lines'][0]['code'] = 'other'
        with self.assertRaisesRegex(OrderReview, 'promotion_policy_review'):
            woo_evidence(order, self.event, self.policy)
