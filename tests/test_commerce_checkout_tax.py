import copy
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
sys.path.insert(0, str(ROOT / 'erpnext/apps/rootedops_commerce'))

from checkout_tax import KEY_ENV, META, application, checkout_runtime, digest, issue, timestamp
from destination_jurisdiction import METADATA_KEY, address_identity, attest, broker_lookup
from draft_mapping import compile_draft
from orders import OrderReview, normalize_order, woo_source
from rootedops_commerce.tax_contract import validate_channel_evidence

DAY = '2026-12-13'
NOW = timestamp(DAY + 'T12:00:00')
SECRET = 'synthetic-checkout-tax-key-independent'
RESOLVER_KEY = 'synthetic-separate-address-attestation'
TOKEN = 't' * 45


def fixtures():
    address = dict(country='US', state='CO', postcode='00000', city='Synthetic', address_1='98 Unseen Way', address_2='')
    dates = dict(valid_from='2026-12-01', valid_through='2026-12-31')
    rate = dict(level='state', authority='Synthetic jurisdiction', jurisdiction_id='synthetic-state',
                account_head='Synthetic Payable', rate_percent='5')
    rule = dict(**dates, evidence_id='synthetic-review', rounding='line', shipping_methods=['flat_rate:17'],
                freight_review_reference='synthetic-shipping-review', source_references=['synthetic-authority'],
                retail_delivery_fee=dict(disposition='not_due', review_reference='synthetic-no-fee'),
                rates={'3': rate}, classes=dict(grocery_food={'rate_ids': ['3']}, shipping={'rate_ids': ['3']}))
    policy = dict(**dates, version=2, prepayment_required=True, enabled=True, site_key='synthetic.invalid',
                  policy_id='synthetic-checkout', merchant_id='synthetic-merchant',
                  address_basis='shipping', shipping_item='FREIGHT',
                  item_classes={'FOOD': 'grocery_food', 'FREIGHT': 'shipping'},
                  destinations={address_identity(address)[1]: rule}, approved_coupons=['store-promo'],
                  coupon_funding={'store-promo': 'seller'})
    config = dict(channel_tax_policy=policy, mappings={'4': dict(erp_item_code='FOOD', sku='SYNTHETIC', ecommerce_id=12)})
    order = dict(id=4002, checkout_nonce='a' * 32, status='pending', customer_id=0, currency='USD',
                 date_created_gmt=DAY + 'T11:59:58', date_modified_gmt=DAY + 'T11:59:59', date_paid_gmt=None,
                 shipping=address, billing={}, prices_include_tax=False, meta_data=[], refunds=[], fee_lines=[],
                 total='10.50', cart_tax='0.40', shipping_tax='0.10', total_tax='0.50', shipping_total='2.00',
                 discount_total='2.00', discount_tax='0.10',
                 coupon_lines=[dict(code='store-promo', discount='2.00', discount_tax='0.10')],
                 line_items=[dict(id=1, product_id=4, variation_id=0, sku='SYNTHETIC', quantity=1,
                                  subtotal='10.00', total='8.00', total_tax='0.40', taxes=[dict(id=3, total='0.40')])],
                 shipping_lines=[dict(id=2, method_id='flat_rate', instance_id=17, total='2.00',
                                      total_tax='0.10', taxes=[dict(id=3, total='0.10')])],
                 tax_lines=[dict(rate_id=3, tax_total='0.40', shipping_tax_total='0.10')])
    draft = dict(currency='USD', company='Synthetic', selling_price_list='Synthetic USD',
                 guest_customer='Synthetic Guest', shipping_item='FREIGHT')
    return order, config, rule, draft


class CheckoutTaxTests(unittest.TestCase):
    def setUp(self):
        self.order, self.config, self.rule, self.draft = fixtures()
        self.policy = self.config['channel_tax_policy']
        patcher = patch.dict(os.environ, {KEY_ENV: SECRET, 'COMMERCE_JURISDICTION_EVIDENCE_KEY': RESOLVER_KEY})
        patcher.start()
        self.addCleanup(patcher.stop)

    def issue(self):
        return issue(json.dumps(self.order).encode(), self.config, SECRET, NOW)

    def test_checkout_reads_atomic_catalog_generation_without_restarting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            base, runtime, staged = (root / name for name in ('base.json', 'runtime.json', 'staged.json'))
            for path in (base, runtime, staged):
                path.write_text(json.dumps(self.config))
                path.chmod(0o600)
            environment = {'COMMERCE_CHECKOUT_CATALOG_RUNTIME': str(runtime)}
            self.assertEqual(checkout_runtime(base, environment), self.config)
            updated = copy.deepcopy(self.config)
            updated['mappings']['8'] = updated['mappings']['4']
            staged.write_text(json.dumps(updated))
            staged.replace(runtime)
            self.assertEqual(checkout_runtime(base, environment), updated)
            updated['channel_tax_policy']['site_key'] = 'other.invalid'
            runtime.write_text(json.dumps(updated))
            with self.assertRaisesRegex(ValueError, 'enrolled store'):
                checkout_runtime(base, environment)

    def event(self, order):
        _, identity = woo_source(json.dumps(order).encode(), self.policy['site_key'], 'synthetic-webhook')
        return normalize_order(order, identity, self.config['mappings'], {'clover_payments': 'clover', '': 'manual_unpaid'},
                               reviewed_mapping=True, pilot_items={'FOOD'}, clover_capture_pilot=True,
                               channel_tax_policy=self.policy, production=True)

    def paid(self):
        proof = self.issue()
        return dict(copy.deepcopy(self.order), status='processing',
                    payment_method='clover_payments' if self.order['total'] != '0.00' else '',
                    transaction_id='synthetic-clover' if self.order['total'] != '0.00' else '',
                    date_paid_gmt=DAY + 'T12:00:01',
                    meta_data=self.order['meta_data'] + [dict(key=META, value=json.dumps(proof))])

    def stage(self, order):
        event = self.event(order)
        draft, quote = compile_draft(event, self.draft)
        taxes = validate_channel_evidence(quote, event, draft, self.policy, self.policy['item_classes'],
                                          checkout_key=SECRET)
        return quote, taxes

    def zero_tax(self):
        self.order.update(cart_tax='0.00', shipping_tax='0.00', total_tax='0.00', tax_lines=[])
        self.order['coupon_lines'][0]['discount_tax'] = '0.00'
        self.order['discount_tax'] = '0.00'
        for row in self.order['line_items'] + self.order['shipping_lines']:
            row.update(total_tax='0.00', taxes=[])

    def test_positive_tax_proof_paid_readback_and_tamper(self):
        paid = self.paid()
        quote, taxes = self.stage(paid)
        self.assertEqual(taxes, [dict(account_head='Synthetic Payable', tax_amount='0.50')])
        for mutation in (lambda order: order['line_items'][0].update(quantity=2),
                         lambda order: order['shipping'].update(address_2='Suite 1'),
                         lambda order: order.update(date_paid_gmt=DAY + 'T12:06:00')):
            changed = copy.deepcopy(paid)
            mutation(changed)
            with self.assertRaises(OrderReview):
                self.event(changed)
        event = self.event(paid)
        draft, _ = compile_draft(event, self.draft)
        quote['prepayment']['signature'] = 'f' * 64
        quote['quote_id'] = digest({key: value for key, value in quote.items() if key != 'quote_id'})
        with self.assertRaisesRegex(ValueError, 'pre-payment proof'):
            validate_channel_evidence(quote, event, draft, self.policy, self.policy['item_classes'],
                                      checkout_key=SECRET)

    def cash_event(self, order):
        _, identity = woo_source(json.dumps(order).encode(), self.policy['site_key'], 'synthetic-webhook')
        return normalize_order(order, identity, self.config['mappings'], {'cod': 'cash'}, reviewed_mapping=True,
                               pilot_items={'FOOD'}, cash_receipt_pilot=True, channel_tax_policy=self.policy, production=True)

    def test_cash_proof_covers_the_order_and_never_a_payment(self):
        self.order['tender'] = 'cash'
        proof = self.issue()
        self.assertEqual((proof['proof']['version'], proof['proof']['tender']), (2, 'cash'))
        meta = [dict(key=META, value=json.dumps(proof))]
        native = {key: value for key, value in self.order.items() if key != 'tender'}
        placed = dict(native, status='processing', payment_method='cod', transaction_id='', meta_data=meta)
        event = self.cash_event(placed)
        draft, quote = compile_draft(event, self.draft)
        self.assertEqual((event['payment_processor'], quote['payment_reference'], quote['paid_at_gmt']), ('cash', None, None))

        def contract(current):
            current['quote_id'] = digest({key: value for key, value in current.items() if key != 'quote_id'})
            return validate_channel_evidence(current, event, draft, self.policy, self.policy['item_classes'],
                                             checkout_key=SECRET)
        self.assertEqual(contract(dict(quote)), [dict(account_head='Synthetic Payable', tax_amount='0.50')])
        # The payment date that WooCommerce gets with the recorded receipt does not change the evidence.
        later = self.cash_event(dict(placed, date_paid_gmt=DAY + 'T18:00:00'))
        self.assertEqual(later['channel_tax_evidence'], event['channel_tax_evidence'])
        for change in (dict(paid_at_gmt=DAY + 'T12:00:01'), dict(payment_reference='synthetic-claim')):
            with self.assertRaises(ValueError):
                contract(dict(quote, **change))
        # Neither kind of proof stands in for the other.
        with self.assertRaises(OrderReview):
            self.event(dict(native, status='processing', payment_method='clover_payments', transaction_id='synthetic-clover',
                            date_paid_gmt=DAY + 'T12:00:01', meta_data=meta))
        for change in (dict(transaction_id='synthetic-clover'), dict(date_created_gmt='2026-12-12T23:59:59')):
            with self.assertRaises(OrderReview):
                self.cash_event(dict(placed, **change))
        self.order.pop('tender')
        with self.assertRaises(OrderReview):
            self.cash_event(dict(placed, meta_data=[dict(key=META, value=json.dumps(self.issue()))]))

    def test_only_an_unpaid_administrator_cash_order_may_already_be_processing(self):
        self.order.update(status='processing', tender='cash', created_via='admin')
        self.assertEqual(self.issue()['proof']['tender'], 'cash')
        for change in (dict(created_via='store-api'), dict(tender=None), dict(date_paid_gmt=DAY + 'T12:00:00'),
                       dict(tender='check')):
            with self.subTest(change), patch.dict(self.order, change), self.assertRaisesRegex(ValueError, 'not eligible'):
                self.issue()

    def test_no_collection_unseen_address_bypasses_irrelevant_rates(self):
        self.zero_tax()
        self.order.update(total='10.00', shipping=dict(self.order['shipping'], state='OR'))
        self.policy['destinations'] = {}
        with self.assertRaisesRegex(OrderReview, 'destination_jurisdiction_review'):
            self.issue()
        self.policy['no_collection'] = {'OR': {
            **self.rule, 'rates': {}, 'classes': {}, 'determination': 'reviewed_no_obligation',
            'review_reference': 'synthetic-reviewed-nexus', 'covers_local_obligations': True}}
        quote, taxes = self.stage(self.paid())
        self.assertEqual(quote['collection_status'], 'no_collection')
        self.assertEqual(quote['lines'][0]['zero_reason'], 'no_collection_obligation')
        self.assertEqual(quote['responsibility']['collector'], 'none')
        self.assertEqual(taxes, [])
        self.policy['no_collection']['OR']['covers_local_obligations'] = False
        with self.assertRaises(OrderReview):
            self.issue()

    def test_free_pickup_fully_discounted_and_no_irrelevant_rate(self):
        self.zero_tax()
        self.order.update(total='0.00', shipping_total='0.00', shipping={}, discount_total='10.00')
        self.order['coupon_lines'][0]['discount'] = '10.00'
        self.order['line_items'][0].update(total='0.00', taxes=[dict(id=99, total='0.00')])
        self.order['shipping_lines'][0].update(total='0.00', method_id='local_pickup')
        self.policy['pickup'] = {'local_pickup:17': {**self.rule, 'shipping_methods': ['local_pickup:17'],
            'rates': {}, 'classes': {}, 'origin': dict(country='US', state='CO', postcode='00000', city='Fixture',
                                                        address_1='10 Fixture Road', address_2='')}}
        quote, taxes = self.stage(self.paid())
        self.assertEqual(quote['channel'], 'pickup')
        self.assertEqual([line['zero_reason'] for line in quote['lines']], ['zero_net_amount', 'zero_net_amount'])
        self.assertEqual(taxes, [])
        self.policy['coupon_funding']['store-promo'] = 'manufacturer'
        with self.assertRaisesRegex(OrderReview, 'promotion_policy_review'):
            self.issue()

    def test_fully_discounted_shipping_still_checks_independent_fee_and_freight(self):
        self.zero_tax()
        self.order.update(total='0.00', shipping_total='0.00', discount_total='10.00')
        self.order['coupon_lines'][0]['discount'] = '10.00'
        self.order['line_items'][0]['total'] = '0.00'
        self.order['shipping_lines'][0]['total'] = '0.00'
        self.policy['destinations'] = {}
        self.policy['zero_consideration'] = {'CO': {
            **self.rule, 'rates': {}, 'classes': {}, 'review_reference': 'synthetic-full-zero-scope',
        }}
        quote, taxes = self.stage(self.paid())
        self.assertEqual(quote['collection_status'], 'not_applicable')
        self.assertEqual(taxes, [])
        fee = self.policy['zero_consideration']['CO']['retail_delivery_fee']
        fee['disposition'] = 'due'
        with self.assertRaisesRegex(OrderReview, 'tax_delivery_fee_review'):
            self.issue()
        fee['disposition'] = 'not_due'
        self.order.update(total='8.55', shipping_total='8.55')
        self.order['shipping_lines'][0]['total'] = '8.55'
        with self.assertRaisesRegex(OrderReview, 'destination_jurisdiction_review'):
            self.issue()

    def test_native_block_pickup_uses_selected_reviewed_origin(self):
        origin = dict(self.order['shipping'])
        self.order.update(total='8.40', shipping_total='0.00', shipping_tax='0.00', total_tax='0.40',
                          shipping=dict(origin, state='OR'), pickup_origin=origin)
        self.order['shipping_lines'][0].update(method_id='pickup_location', instance_id=0,
                                              total='0.00', total_tax='0.00', taxes=[])
        self.order['tax_lines'][0]['shipping_tax_total'] = '0.00'
        self.policy['pickup'] = {'pickup_location:0': {
            **self.rule, 'origin': origin, 'shipping_methods': ['pickup_location:0']}}
        quote, taxes = self.stage(self.paid())
        self.assertEqual(quote['channel'], 'pickup')
        self.assertEqual(quote['address_ref'], address_identity(origin)[1])
        self.assertEqual(taxes, [dict(account_head='Synthetic Payable', tax_amount='0.40')])
        for current in (None, dict(origin, address_1='17 Different Location')):
            self.order['pickup_origin'] = current
            with self.assertRaisesRegex(OrderReview, 'tax_sourcing_method_review'):
                self.issue()

    def test_optional_freight_requires_complete_explicit_profile_coverage(self):
        self.zero_tax()
        self.order.update(total='8.55', shipping_total='8.55', discount_total='29.85')
        self.order['coupon_lines'][0]['discount'] = '29.85'
        self.order['line_items'][0].update(subtotal='29.85', total='0.00', quantity=3)
        self.order['shipping_lines'][0]['total'] = '8.55'
        profile = 'municipal:synthetic-city|state:synthetic-state'
        self.policy['address_resolution'] = dict(enabled=True, provider='synthetic', datasets=['v1'], profiles={profile: {
            **self.rule, 'country': 'US', 'state': 'CO', 'classes': {}, 'rates': {}, 'freight_policy': 'optional'}})
        self.policy['freight_policies'] = {'optional': dict(treatment='optional_separately_stated_exempt',
            methods=['flat_rate:17'], profiles=[profile], pickup_offer_reference='synthetic-zone-audit',
            authority_reference='synthetic-authority')}
        self.policy['destinations'] = {}

        def resolve(address, _):
            return dict(match='exact', matched_address_ref=address_identity(address)[1], provider='synthetic',
                        dataset='v1', record_id='synthetic-return', jurisdictions=[
                            dict(level='state', id='synthetic-state'), dict(level='municipal', id='synthetic-city')])

        def attest_current():
            proof = attest(self.order['shipping'], DAY, self.policy, resolve, RESOLVER_KEY)
            self.order['meta_data'] = [dict(key=METADATA_KEY, value=json.dumps(proof))]

        attest_current()
        quote, taxes = self.stage(self.paid())
        self.assertEqual(quote['lines'][1]['zero_reason'], 'optional_separately_stated_freight')
        self.assertEqual(taxes, [])
        self.policy['freight_policies']['optional']['profiles'] = []
        attest_current()
        with self.assertRaisesRegex(OrderReview, 'tax_shipping_policy_review'):
            self.issue()

    def test_private_gate_unavailable_tax_returns_no_proof(self):
        app = application(self.config, TOKEN, SECRET, clock=lambda: NOW)

        def request(order, token=TOKEN):
            raw = json.dumps(order).encode()
            status = []
            response = app(dict(REQUEST_METHOD='POST', PATH_INFO='/verify', CONTENT_LENGTH=str(len(raw)),
                                HTTP_AUTHORIZATION='Bearer ' + token, **{'wsgi.input': BytesIO(raw)}),
                           lambda code, _: status.append(code))
            return status[0], json.loads(b''.join(response))

        self.assertEqual(request(self.order, 'wrong')[0], '404 Not Found')
        self.assertIn('proof', request(self.order)[1])
        self.policy['destinations'] = {}
        code, body = request(self.order)
        self.assertEqual(code, '503 Service Unavailable')
        self.assertEqual(body['error'], 'destination_jurisdiction_review')
        self.assertNotIn('proof', body)
        self.assertNotIn(self.order['shipping']['address_1'], json.dumps(body))

    def test_authenticated_broker_uses_complete_address_and_effective_day(self):
        profile = 'state:synthetic-state'
        self.policy.update(destinations={}, address_resolution=dict(
            enabled=True, provider='synthetic-broker', datasets=['v1'],
            profiles={profile: dict(self.rule, country='US', state='CO')}))
        broker = MagicMock()
        response = broker.open.return_value.__enter__.return_value
        lookup = broker_lookup('https://broker.invalid/lookup', 'b' * 45, opener=broker)
        address, reference = address_identity(self.order['shipping'])
        result = dict(effective_date=DAY, match='exact', matched_address_ref=reference, provider='synthetic-broker',
                      dataset='v1', record_id='synthetic-result',
                      jurisdictions=[dict(level='state', id='synthetic-state')])
        response.read.return_value = json.dumps(result).encode()
        envelope = issue(json.dumps(self.order).encode(), self.config, SECRET, NOW, resolver=lookup)
        call = broker.open.call_args
        self.assertEqual(call.kwargs, {'timeout': 2})
        self.assertEqual(json.loads(call.args[0].data), dict(address=address, effective_date=DAY))
        self.assertEqual(json.loads(envelope['jurisdiction'])['packet']['profile'], profile)
        response.read.return_value = json.dumps(dict(result, effective_date='2026-12-12')).encode()
        with self.assertRaisesRegex(OrderReview, 'destination_jurisdiction_review'):
            issue(json.dumps(self.order).encode(), self.config, SECRET, NOW, resolver=lookup)


class ErpVariations:
    """ERPNext's answer for sellable Woo IDs: a variation is known by its own ID, never by its parent."""

    def __init__(self, items):
        self.items, self.asked = items, []

    def lookup(self, products, retained, day):
        self.asked.append(list(products))
        found = {}
        for product in products:
            row = self.items.get(product)
            mapping = None if row is None else dict(zip(('item', 'sku', 'product_id', 'ecommerce_id'), row))
            found[product] = dict(mapping=mapping, disabled=False, review=None)
        return found


class VariationCheckoutTaxTests(unittest.TestCase):
    """A newly published variation (#238): signed checkout tax with no installed product list."""

    def setUp(self):
        self.order, self.config, self.rule, self.draft = fixtures()
        self.policy = self.config['channel_tax_policy']
        del self.config['mappings']  # Only ERPNext knows the new variation.
        self.order['line_items'][0].update(product_id=40, variation_id=41, sku='FAM-VARIATION')
        self.catalog = ErpVariations({'41': ('FOOD', 'FAM-VARIATION', 40, 77)})
        patcher = patch.dict(os.environ, {KEY_ENV: SECRET, 'COMMERCE_JURISDICTION_EVIDENCE_KEY': RESOLVER_KEY})
        patcher.start()
        self.addCleanup(patcher.stop)

    def issue(self):
        return issue(json.dumps(self.order).encode(), self.config, SECRET, NOW, catalog=self.catalog)

    def event(self, order, mappings):
        _, identity = woo_source(json.dumps(order).encode(), self.policy['site_key'], 'synthetic-webhook')
        return normalize_order(order, identity, mappings, {'clover_payments': 'clover'}, reviewed_mapping=True,
                               pilot_items={'FOOD'}, clover_capture_pilot=True, channel_tax_policy=self.policy,
                               production=True)

    def test_discounted_variation_is_signed_and_booked_against_its_own_item(self):
        proof = self.issue()
        self.assertEqual(self.catalog.asked, [['41']])
        paid = dict(copy.deepcopy(self.order), status='processing', payment_method='clover_payments',
                    transaction_id='synthetic-clover', date_paid_gmt=DAY + 'T12:00:01',
                    meta_data=[dict(key=META, value=json.dumps(proof))])
        mappings = {'41': dict(erp_item_code='FOOD', sku='FAM-VARIATION', product_id=40, ecommerce_id=77)}
        event = self.event(paid, mappings)
        self.assertEqual([(line['erp_item_code'], line['ecommerce_id']) for line in event['lines']], [('FOOD', 77)])
        draft, quote = compile_draft(event, self.draft)
        taxes = validate_channel_evidence(quote, event, draft, self.policy, self.policy['item_classes'],
                                          checkout_key=SECRET)
        self.assertEqual(taxes, [dict(account_head='Synthetic Payable', tax_amount='0.50')])
        # Selling a different variation of the same parent after signing invalidates the proof.
        changed = copy.deepcopy(paid)
        changed['line_items'][0]['variation_id'] = 42
        with self.assertRaises(OrderReview):
            self.event(changed, dict(mappings, **{'42': mappings['41']}))

    def test_the_parent_is_never_used_for_a_variation(self):
        self.catalog.items = {'40': ('FOOD', 'PARENT', 40, 1)}
        with self.assertRaises(OrderReview) as refused:
            self.issue()
        self.assertEqual(str(refused.exception), 'item_unmapped')
