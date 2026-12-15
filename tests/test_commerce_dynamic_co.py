"""GIS civic results with synthetic rate IDs and accounting."""
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
import os
import unittest
from unittest.mock import patch

from test_commerce_checkout_tax import DAY, NOW, SECRET, fixtures
from checkout_co_gis import cart_rates, determine
from checkout_tax import KEY_ENV, META, digest, issue, policy_for_paid_order
from destination_jurisdiction import address_identity
from draft_mapping import compile_draft
from orders import OrderReview, normalize_order, woo_source
from rootedops_commerce.tax_contract import channel_policy_for_quote, validate_channel_evidence

CITIES = {
    'Greeley': [('county', 'Weld', '0', '0'), ('municipal', 'Greeley', '0.0411', '0.0346')],
    'Boulder': [('county', 'Boulder County', '0.01335', None), ('municipal', 'Boulder', '0.0386', '0.0386'),
                ('special_district', 'Colorado RTD', '0.01', None),
                ('special_district', 'Scientific and Cultural Facilities District', '0.001', None)],
    'Johnstown': [('county', 'Weld', '0', '0'), ('municipal', 'Johnstown', '0.035', '0.035')],
}
TOTALS = {'Greeley': ('0.0701', '0.0346'), 'Boulder': ('0.09195', '0.0386'),
          'Johnstown': ('0.064', '0.035')}


def geographic_id(name):
    return hashlib.sha256(name.upper().encode()).hexdigest()[:32]


def location(address, day, kind):
    _, ref = address_identity(address)
    city = address['city'].title()
    taxes = []
    for level, name, sales, food in [('state', 'Colorado', '0.029', None), *CITIES[city]]:
        amount = food if kind == 623 else sales
        tax_type = 'Grocery' if city == 'Greeley' and level == 'municipal' and kind == 623 else 'Sales'
        taxes.append(dict(level=level, id=geographic_id(name), name=name, tax_type=tax_type,
                          answer='exempt' if amount is None else 'taxable', rate=Decimal(amount or sales)))
    return dict(matched_address_ref=ref, effective_date=day, location_code='00-' + str(list(CITIES).index(city)),
                classification_id=kind, record_id='sha256:' + 'a' * 64,
                total_rate=sum(row['rate'] for row in taxes if row['answer'] == 'taxable'), taxes=taxes)


def settings(config, rule):
    policy = config['channel_tax_policy']
    rule = {**rule, 'rates': {}, 'classes': {}, 'shipping_methods': ['flat_rate:17', 'local_pickup:2']}
    policy['destinations'] = {}
    policy['item_classes'].update(KIT='cultivation_supply', SUPP='other_reviewed')
    config['mappings'].update({'5': dict(erp_item_code='KIT', sku='KIT', ecommerce_id=13),
                               '6': dict(erp_item_code='SUPP', sku='SUPP', ecommerce_id=14)})
    authorities = {}
    next_id = 7
    for city in CITIES:
        for kind in (1, 623, 235):
            for row in location(destination(city), DAY, kind)['taxes']:
                key = row['level'] + ':' + row['id']
                authority = authorities.setdefault(key, dict(name=row['name'], tax_types={}))
                if city == 'Johnstown':
                    authority['optional_freight_reference'] = 'synthetic state-administered review'
                tax = authority['tax_types'].setdefault(row['tax_type'], dict(
                    account_head=row['name'] + ' ' + row['tax_type'] + ' Liability', rate_ids={}))
                if row['answer'] == 'taxable' and row['rate'] and str(row['rate']) not in tax['rate_ids']:
                    tax['rate_ids'][str(row['rate'])] = str(next_id)
                    next_id += 1
    policy['co_gis'] = dict(item_classifications={'FOOD': 623, 'KIT': 1, 'SUPP': 235},
                            authorities=authorities, rule=rule, optional_freight=dict(
                                methods=['flat_rate:17'], pickup_offer_reference='synthetic pickup audit'))
    return policy


def destination(city):
    return dict(country='US', state='CO', postcode='80000', city=city, address_1='12 Fixture St', address_2='')


class ColoradoDynamicTest(unittest.TestCase):
    def setUp(self):
        self.order, self.config, rule, self.draft = fixtures()
        self.policy = settings(self.config, rule)
        self.calls = []

    def lookup(self, address, day, kind):
        self.calls.append(kind)
        return location(address, day, kind)

    def test_civic_rates_distinct_types_and_no_checkout_writes(self):
        for city, (general, food) in TOTALS.items():
            with self.subTest(city=city):
                self.calls.clear()
                result = cart_rates(dict(address=destination(city), method='flat_rate:17',
                                         products=[4, 5, 6, 4]), self.config, DAY, self.lookup)
                for product, fraction in [('4', food), ('5', general), ('6', general)]:
                    self.assertEqual(sum(Decimal(row['rate_percent']) for row in result[product].values()),
                                     Decimal(fraction) * 100)
                self.assertCountEqual(self.calls, [1, 623, 235])
                self.assertEqual(result['5'], result['6'])
                if city == 'Greeley':
                    self.assertFalse(set(result['4']) & set(result['5']))
                if city == 'Boulder':
                    self.assertEqual(len(result['5']), 5)
                    self.assertEqual(len(result['4']), 1)

    def prepared(self, city):
        self.order['shipping'] = destination(city)
        self.order['shipping_lines'][0].update(total='0.00', total_tax='0.00', taxes=[])
        self.order.update(shipping_total='0.00', shipping_tax='0.00', discount_tax='0.07',
                          cart_tax='0.98', total_tax='0.98', total='18.98')
        self.order['coupon_lines'][0]['discount_tax'] = '0.07'
        self.order['line_items'].append(dict(id=3, product_id=5, variation_id=0, sku='KIT', quantity=2,
                                            subtotal='10.00', total='10.00', total_tax='0.70', taxes=[]))
        rows = cart_rates(dict(address=self.order['shipping'], method='flat_rate:17', products=[4, 5]),
                          self.config, DAY, self.lookup)
        self.order['tax_lines'] = []
        for line, amounts in zip(self.order['line_items'], (['0.28'], ['0.29', '0.41'])):
            rates = rows[str(line['product_id'])]
            line['taxes'] = [dict(id=int(key), total=val) for key, val in zip(rates, amounts)]
            line['total_tax'] = str(sum(map(Decimal, amounts)))
            self.order['tax_lines'].extend(dict(rate_id=int(key), rate_percent=value['rate_percent'],
                                                label=value['native_label'], compound=False,
                                                tax_total=val, shipping_tax_total='0.00')
                                           for (key, value), val in zip(rates.items(), amounts))

    def test_cohort_requires_the_complete_reviewed_jurisdiction_set(self):
        origin = destination('Johnstown')
        rows = location(origin, DAY, 1)['taxes']
        self.policy['co_gis']['approved_jurisdiction_sets'] = [
            '|'.join(sorted(f"{row['level']}:{row['id']}" for row in rows))
        ]
        address, reference = address_identity(origin)
        # A fully discounted basket still needs geographic evidence for the cohort.
        evidence, _ = determine(self.policy, address, reference, DAY, 'flat_rate:17', [], False, self.lookup)
        self.assertEqual(set(evidence['determinations']), {'1'})

        def unincorporated(address, day, code):
            result = location(address, day, code)
            result['taxes'] = [row for row in result['taxes'] if row['level'] != 'municipal']
            result['total_rate'] = sum(row['rate'] for row in result['taxes'] if row['answer'] == 'taxable')
            return result

        with self.assertRaisesRegex(OrderReview, 'colorado_gis_review'):
            determine(self.policy, address, reference, DAY, 'flat_rate:17', ['KIT'], False, unincorporated)

    def issue(self):
        return issue(json.dumps(self.order).encode(), self.config, SECRET, NOW, calculator=self.lookup)

    def event(self, payload, proof):
        order = dict(payload, status='processing', payment_method='clover_payments',
                     transaction_id='synthetic-clover', date_paid_gmt=DAY + 'T12:00:01',
                     meta_data=[dict(key=META, value=json.dumps(proof))])
        _, identity = woo_source(json.dumps(order).encode(), self.policy['site_key'], 'synthetic-webhook')
        with patch.dict(os.environ, {KEY_ENV: SECRET}):
            return normalize_order(order, identity, self.config['mappings'], {'clover_payments': 'clover'},
                                   reviewed_mapping=True, pilot_items={'FOOD', 'KIT'}, clover_capture_pilot=True,
                                   channel_tax_policy=self.policy, production=True)

    def test_mixed_grocery_sale_order_immutable_proof_and_liabilities(self):
        self.prepared('Greeley')
        proof = self.issue()
        count = len(self.calls)
        event = self.event(self.order, proof)
        draft, quote = compile_draft(event, self.draft)
        taxes = validate_channel_evidence(quote, event, draft, self.policy, self.policy['item_classes'],
                                          checkout_key=SECRET)
        self.assertEqual(len(self.calls), count)
        self.assertEqual({r['account_head']: r['tax_amount'] for r in taxes}, {
            'Greeley Grocery Liability': '0.28', 'Greeley Sales Liability': '0.41',
            'Colorado Sales Liability': '0.29'})
        mutated = deepcopy(self.order)
        mutated['shipping']['address_1'] = '18 Other Fixture St'
        with self.assertRaises(OrderReview):
            self.event(mutated, proof)
        quote['components'][0]['account_head'] = 'Incorrect Liability'
        quote['quote_id'] = digest({k: v for k, v in quote.items() if k != 'quote_id'})
        with self.assertRaises(ValueError):
            validate_channel_evidence(quote, event, draft, self.policy, self.policy['item_classes'],
                                      checkout_key=SECRET)
        self.order['tax_lines'][0]['rate_percent'] = '9.99'
        with self.assertRaisesRegex(OrderReview, 'tax_rate_review'):
            self.issue()

    def test_retained_signed_policy_survives_checkout_rollover(self):
        self.prepared('Greeley')
        proof = self.issue()
        historic = deepcopy(self.policy)
        event = self.event(self.order, proof)
        draft, quote = compile_draft(event, self.draft)
        key = proof['proof']['policy_sha256']
        current = deepcopy(historic)
        current['policy_id'] = 'synthetic-next'
        paid = dict(self.order, meta_data=[dict(key=META, value=json.dumps(proof))])
        with patch.dict(os.environ, {KEY_ENV: SECRET}):
            self.assertEqual(policy_for_paid_order(paid, current, {key: historic}), historic)
            self.event(self.order, proof)
            with self.assertRaises(OrderReview):
                policy_for_paid_order(paid, current, {'incorrect': historic})
        selected = channel_policy_for_quote(quote, current, {key: historic})
        self.assertTrue(validate_channel_evidence(quote, event, draft, selected,
                                                  self.policy['item_classes'], checkout_key=SECRET))
        with self.assertRaises(ValueError):
            channel_policy_for_quote(quote, current, {key: dict(historic, merchant_id='different')})

    def test_free_net_and_paid_freight_require_only_material_lookups(self):
        self.calls.clear()
        self.order.update(shipping=destination('Johnstown'), total='8.55', cart_tax='0.00', total_tax='0.00',
                          shipping_tax='0.00', shipping_total='8.55', discount_total='10.00',
                          discount_tax='0.00', tax_lines=[])
        self.order['line_items'][0].update(total='0.00', total_tax='0.00', taxes=[])
        self.order['coupon_lines'][0].update(discount='10.00', discount_tax='0.00')
        self.order['shipping_lines'][0].update(total='8.55', total_tax='0.00', taxes=[])
        self.order['shipping_lines'][0]['total'] = '8.55'
        proof = self.issue()
        self.assertEqual(self.calls, [1])
        self.assertEqual(set(proof['co_gis']['determinations']), {'1'})
        self.order['shipping'] = destination('Greeley')
        with self.assertRaisesRegex(OrderReview, 'colorado_gis_review'):
            self.issue()
        self.order.update(total='0.00', shipping_total='0.00')
        self.order['shipping_lines'][0]['total'] = '0.00'
        proof = issue(json.dumps(self.order).encode(), self.config, SECRET, NOW, calculator=None)
        self.assertEqual(proof['co_gis']['determinations'], {})

    def test_unknown_native_rate_provider_failure_and_dynamic_pickup(self):
        address = destination('Greeley')
        _, reference = address_identity(address)
        request = dict(address=address, method='local_pickup:2', products=[4])
        self.policy['pickup'] = {'local_pickup:2': {'origin': address, 'co_gis': True}}
        request['address'] = {}
        self.assertTrue(cart_rates(request, self.config, DAY, self.lookup)['4'])
        with self.assertRaisesRegex(OrderReview, 'colorado_gis_review'):
            determine(self.policy, address, reference, DAY, 'flat_rate:17', {'FOOD'}, False, None)
        identity = 'municipal:' + geographic_id('Greeley')
        self.policy['co_gis']['authorities'][identity]['tax_types']['Grocery']['rate_ids'].clear()
        with self.assertRaisesRegex(OrderReview, 'colorado_gis_review'):
            cart_rates(request, self.config, DAY, self.lookup)
