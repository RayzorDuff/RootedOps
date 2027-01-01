"""Checkout uses current ERPNext products. Reproduces production: 24 installed products, no catalog job."""
import copy
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import test_commerce_checkout_tax as base
from test_commerce_checkout_tax import DAY, KEY_ENV, META, NOW, SECRET, TOKEN, digest
sys.path.insert(0, str(base.ROOT / 'scripts'))
from checkout_catalog import ErpProducts, configured
from checkout_tax import application, issue
from commerce_component_deploy import refresh_checkout_catalog
from commerce_order_worker_env import project
from draft_mapping import compile_draft
from orders import OrderReview, normalize_order, woo_source
from rootedops_commerce.tax_contract import validate_channel_evidence

FOOD = dict(review_id='a' * 64, commercial_class='grocery_food', gis_classification=623)
SUPPLY = dict(review_id='b' * 64, commercial_class='cultivation_supply', gis_classification=1)


class Erp:
    """Answers like item_tax_review.checkout_products."""

    def __init__(self):
        self.products, self.items, self.calls, self.failure = {}, {}, 0, None

    def add(self, product, item, sku, review, *, ecommerce_id=None, disabled=False, product_id=None):
        self.products[str(product)] = dict(item=item, sku=sku, product_id=product_id or product, ecommerce_id=ecommerce_id)
        self.items[item] = dict(disabled=disabled, review=review)

    def __call__(self, origin, authorization, query, *, ca_file=None):
        self.calls += 1
        if self.failure:
            raise self.failure
        items = set(json.loads(query['items']))
        products = {p: self.products.get(p) for p in json.loads(query['products'])}
        items |= {row['item'] for row in products.values() if row and row['item']}
        return dict(day=DAY, products=products, items={i: self.items[i] for i in items if i in self.items})


class CheckoutCatalogTest(unittest.TestCase):
    def setUp(self):
        self.order, self.config, self.rule, self.draft = base.fixtures()
        self.policy = self.config['channel_tax_policy']
        # Representative installed policy: exactly 24 products and no catalog job.
        for number in range(1, 24):
            self.config['mappings'][str(100 + number)] = dict(erp_item_code=f'OLD-{number}', sku=f'OLD-{number}', ecommerce_id=100 + number)
            self.policy['item_classes'][f'OLD-{number}'] = 'grocery_food'
        self.assertEqual(len(self.config['mappings']), 24)
        self.policy_before = digest(self.policy)
        self.erp, self.time = Erp(), 0
        self.erp.items['FOOD'] = dict(disabled=False, review=None)
        self.catalog = ErpProducts('https://erp.example.test', 'token synthetic', 'synthetic.invalid',
                                   call=self.erp, clock=lambda: self.time)
        patcher = patch.dict(os.environ, {KEY_ENV: SECRET})
        patcher.start()
        self.addCleanup(patcher.stop)

    def buy(self, product, sku, *, variation=0):
        self.order['line_items'][0].update(product_id=product, variation_id=variation, sku=sku)

    def issue(self, catalog=True):
        return issue(json.dumps(self.order).encode(), self.config, SECRET, NOW, catalog=self.catalog if catalog else None)

    def refused(self, code, reason=None, **kwargs):
        with self.assertRaises(OrderReview) as caught:
            self.issue(**kwargs)
        self.assertEqual(caught.exception.code, code)
        if reason:
            self.assertEqual(caught.exception.reason, reason)

    def stage(self, proof, mappings, *, classes=None, policy=None):
        paid = dict(copy.deepcopy(self.order), status='processing', payment_method='clover_payments',
                    transaction_id='synthetic-clover', date_paid_gmt=DAY + 'T12:00:01',
                    meta_data=[dict(key=META, value=json.dumps(proof))])
        _, identity = woo_source(json.dumps(paid).encode(), self.policy['site_key'], 'synthetic-webhook')
        event = normalize_order(paid, identity, mappings, {'clover_payments': 'clover'}, reviewed_mapping=True,
                                pilot_items={m['erp_item_code'] for m in mappings.values()}, clover_capture_pilot=True,
                                channel_tax_policy=policy or self.policy, production=True)
        draft, quote = compile_draft(event, self.draft)
        classes = classes or {**self.policy['item_classes'],
                              **{i: r['commercial_class'] for i, r in (quote.get('item_tax') or {}).items()}}
        return quote, validate_channel_evidence(quote, event, draft, self.policy, classes, checkout_key=SECRET)

    def test_installed_list_alone_reproduces_the_production_refusal(self):
        self.buy(252, 'NEW-25')
        self.refused('item_unmapped', catalog=False)

    def test_new_products_need_only_their_erpnext_record(self):
        for product in (252, 253):
            with self.subTest(product):
                item = f'NEW-{product}'
                self.buy(product, item)
                self.erp.add(product, item, item, FOOD, ecommerce_id=product)
                proof = self.issue()
                self.assertEqual(proof['item_tax'], {item: FOOD})
                quote, taxes = self.stage(proof, {str(product): dict(erp_item_code=item, sku=item, ecommerce_id=product)})
                self.assertEqual(taxes, [dict(account_head='Synthetic Payable', tax_amount='0.50')])
                self.assertEqual(quote['policy_sha256'], self.policy_before)
        self.assertEqual(digest(self.policy), self.policy_before)
        self.assertEqual(len(self.config['mappings']), 24)

    def test_existing_product_without_newer_records_keeps_its_policy_class(self):
        proof = self.issue()
        self.assertNotIn('item_tax', proof)
        self.stage(proof, self.config['mappings'])
        # Evidence issued before this change, without any ERPNext read, validates the same way.
        self.stage(self.issue(catalog=False), self.config['mappings'])

    def test_product_without_mushroomprocess_stock_and_a_variation(self):
        self.erp.add(300, 'MUG', 'MUG', FOOD)
        self.buy(300, 'MUG')
        self.assertIn('proof', self.issue())
        with self.assertRaises(OrderReview) as caught:  # Admission never invents an inventory identity.
            self.stage(self.issue(), {'300': dict(erp_item_code='MUG', sku='MUG', ecommerce_id=None)})
        self.assertEqual(caught.exception.code, 'item_mapping_review')
        self.erp.add(302, 'MUG-L', 'MUG-L', FOOD, product_id=301)
        self.buy(301, 'MUG-L', variation=302)
        self.assertIn('proof', self.issue())

    def test_real_problems_have_their_own_codes(self):
        self.buy(252, 'NEW-25')
        self.refused('item_unmapped', 'erp_mapping_missing')
        self.erp.add(252, 'NEW-25', 'NEW-25', None, ecommerce_id=25)
        self.refused('tax_classification_review', 'erp_item_unclassified')
        self.erp.add(252, 'NEW-25', 'OTHER-SKU', FOOD, ecommerce_id=25)
        self.refused('item_mapping_review')
        self.time += 60
        self.erp.add(252, 'NEW-25', 'NEW-25', FOOD, ecommerce_id=25, disabled=True)
        self.refused('item_disabled', 'erp_item_disabled')
        self.time += 60
        self.erp.products['252'] = dict(item=None, ambiguous=True)
        self.refused('item_mapping_review', 'erp_mapping_ambiguous')
        # A class whose tax the policy does not define is a genuine tax determination failure.
        self.time += 60
        self.erp.add(252, 'NEW-25', 'NEW-25', SUPPLY, ecommerce_id=25)
        with self.assertRaises(OrderReview) as caught:
            self.issue()
        self.assertNotIn(caught.exception.code, ('item_unmapped', 'item_mapping_review', 'catalog_identity_unavailable'))

    def test_erpnext_outage_uses_only_recent_complete_answers(self):
        self.erp.add(252, 'NEW-25', 'NEW-25', FOOD, ecommerce_id=25)
        self.buy(252, 'NEW-25')
        self.issue(); self.issue()
        self.assertEqual(self.erp.calls, 1)
        self.erp.failure = URLError('down')
        self.time = 600
        self.issue()
        self.time = 3601
        self.refused('catalog_identity_unavailable', 'erp_unreachable')
        self.erp.failure = HTTPError('https://erp.example.test', 403, 'no', {}, None)
        self.refused('catalog_identity_unavailable', 'erp_http_403')
        self.assertEqual(self.request()[0], '503 Service Unavailable')

    def test_changed_classification_is_read_again(self):
        self.erp.add(252, 'NEW-25', 'NEW-25', None, ecommerce_id=25)
        self.buy(252, 'NEW-25')
        self.refused('tax_classification_review')
        self.erp.items['NEW-25']['review'] = FOOD  # Saved once in ERPNext; the next attempt succeeds.
        self.assertEqual(self.issue()['item_tax']['NEW-25'], FOOD)

    def test_signed_classification_cannot_be_replaced(self):
        self.erp.add(252, 'NEW-25', 'NEW-25', FOOD, ecommerce_id=25)
        self.buy(252, 'NEW-25')
        proof, mapping = self.issue(), {'252': dict(erp_item_code='NEW-25', sku='NEW-25', ecommerce_id=25)}
        for change in ({'NEW-25': dict(FOOD, review_id='c' * 64)}, {'NEW-25': dict(FOOD, commercial_class='shipping')},
                       {'NEW-25': SUPPLY}, {'FREIGHT': FOOD}, None):
            with self.subTest(change), self.assertRaises(OrderReview):
                self.stage(dict(proof, item_tax=change), mapping)
        with self.assertRaisesRegex(ValueError, 'classification evidence differs'):
            self.stage(proof, mapping, classes=dict(self.policy['item_classes'], **{'NEW-25': 'other_reviewed'}))

    def request(self):
        app = application(self.config, TOKEN, SECRET, catalog=self.catalog, clock=lambda: NOW)
        raw, seen = json.dumps(self.order).encode(), []
        body = b''.join(app({'REQUEST_METHOD': 'POST', 'PATH_INFO': '/verify', 'CONTENT_LENGTH': str(len(raw)),
                             'HTTP_AUTHORIZATION': 'Bearer ' + TOKEN, 'wsgi.input': BytesIO(raw)},
                            lambda status, headers: seen.append(status)))
        return seen[0], json.loads(body)

    def test_private_ca_never_applies_to_a_production_name(self):
        environment = dict(COMMERCE_CATALOG_ERP_READ_AUTHORIZATION='token x', COMMERCE_ISOLATED_CA_FILE='/ca')
        self.assertIsNone(configured(self.config, environment))
        for origin, expected in (('https://erp.danks.store', None), ('https://erp.c5.test', '/ca')):
            self.assertEqual(configured(self.config, dict(environment, COMMERCE_CATALOG_ERP_ORIGIN=origin)).ca_file, expected)
        with self.assertRaises(ValueError):
            configured(self.config, dict(environment, COMMERCE_CATALOG_ERP_ORIGIN='http://erp.danks.store'))


class UpgradeTest(unittest.TestCase):
    def test_upgrade_adds_only_the_catalog_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dotenv, staged = root / '.env', root / 'commerce-checkout-tax.env'

            def write(**extra):
                values = dict(COMMERCE_CHECKOUT_TAX_TOKEN='x' * 48, COMMERCE_CHECKOUT_TAX_EVIDENCE_KEY='e' * 40, **extra)
                dotenv.write_text(''.join(f'{k}={v}\n' for k, v in values.items()))
                dotenv.chmod(0o600)
            catalog = dict(COMMERCE_CATALOG_ERP_READ_AUTHORIZATION='token a:b', COMMERCE_CATALOG_ERP_ORIGIN='https://erp.danks.store')
            refresh = lambda **k: refresh_checkout_catalog(dotenv, root, project, **k)  # noqa: E731
            write()
            self.assertEqual(refresh(), 'not_applicable')
            project(dotenv, staged, 'checkout-tax')
            (root / 'commerce-checkout-tax-authorized').write_text('checkout-tax:x\n')
            self.assertEqual(refresh(), 'catalog_settings_missing')
            write(**catalog)
            before = staged.read_bytes()
            self.assertEqual(refresh(dry_run=True), 'pending')
            self.assertEqual(staged.read_bytes(), before)
            self.assertEqual(refresh(), 'refreshed')
            self.assertEqual(refresh(), 'current')
            write(**catalog, COMMERCE_CO_TTR_API_TOKEN='rotated')
            self.assertEqual(refresh(), 'renewal_required')
            self.assertNotIn(b'rotated', staged.read_bytes())


if __name__ == '__main__':
    unittest.main()
