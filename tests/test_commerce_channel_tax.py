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

    def test_new_addresses_share_only_the_reviewed_jurisdiction_profile(self):
        from unittest.mock import patch
        from destination_jurisdiction import METADATA_KEY, address_identity, attest, jurisdiction_key

        secret = 'synthetic-resolver-evidence-signing-only'
        jurisdictions = [{'level': 'state', 'id': 'synthetic-state'},
                         {'level': 'municipal', 'id': 'synthetic-city'}]
        profile_key = jurisdiction_key(jurisdictions)
        self.policy['destinations'] = {}
        self.policy['address_resolution'] = dict(enabled=True, provider='synthetic-resolver',
            datasets=['synthetic-r1'], profiles={profile_key: dict(self.rule, country='US', state='CO')})
        observed = []

        def lookup(address, day):
            observed.append((address, day))
            return dict(match='exact', matched_address_ref=address_identity(address)[1],
                        provider='synthetic-resolver', dataset='synthetic-r1', record_id='synthetic-record',
                        jurisdictions=jurisdictions)

        date = self.event['commercial']['order_date']
        order = copy.deepcopy(self.order)
        order['shipping']['address_1'] = '77 Unseen St'
        attestation = attest(order['shipping'], date, self.policy, lookup, secret)
        order['meta_data'] = [dict(key=METADATA_KEY, value=json.dumps(attestation))]
        with patch.dict('os.environ', {'COMMERCE_JURISDICTION_EVIDENCE_KEY': secret}):
            quote = woo_evidence(order, self.event, self.policy)
            self.assertEqual(quote['jurisdiction_profile'], profile_key)
            self.assertEqual(observed[0][0]['address_1'], '77 UNSEEN ST')
            event = dict(self.event, channel_tax_evidence=quote)
            draft, quote = compile_draft(event, dict(currency='USD', company='Synthetic',
                selling_price_list='Synthetic USD', shipping_item='FREIGHT', guest_customer='Synthetic Guest'))
            self.assertEqual(validate_channel_evidence(quote, event, draft, self.policy,
                             self.policy['item_classes'])[0]['tax_amount'], '0.45')

            order['shipping']['address_1'] = '78 Unseen St'
            with self.assertRaisesRegex(OrderReview, 'destination_jurisdiction_review'):
                woo_evidence(order, event, self.policy)
            with self.assertRaisesRegex(ValueError, 'complete checkout address'):
                attest(order['shipping'], date, self.policy,
                       lambda a, d: dict(lookup(a,d), match='ambiguous'), secret)

    def test_resolver_rejects_unknown_or_duplicate_jurisdictions(self):
        from destination_jurisdiction import jurisdiction_key

        state = dict(level='state', id='synthetic-state')
        with self.assertRaisesRegex(ValueError, 'Ambiguous'):
            jurisdiction_key([state, state])
        with self.assertRaisesRegex(ValueError, 'Stable'):
            jurisdiction_key([state, dict(level='postcode', id='12345')])

    def test_destination_review_codes_can_be_persisted_without_raw_errors(self):
        from unittest.mock import MagicMock
        from inbox import Inbox

        connect = MagicMock()
        db = connect.return_value.__enter__.return_value
        inbox = Inbox(connect)
        claim = dict(key=('woocommerce', 'fixture', 'event'), token='lease')
        for code in ('destination_jurisdiction_review', 'promotion_policy_review', 'erp_preflight:native_pricing'):
            inbox.fail(claim, code)
            self.assertIn(code, db.execute.call_args.args[1])
        with self.assertRaisesRegex(ValueError, 'safe error code'):
            inbox.fail(claim, 'erp_preflight:private exception text')
