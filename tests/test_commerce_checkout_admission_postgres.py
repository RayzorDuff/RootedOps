"""Paid checkouts of products outside the installed 24 reach a MushroomProcess reservation without configuration."""
import base64
import copy
import hashlib
import hmac
import json
import os
import unittest
from unittest.mock import patch

import test_commerce_checkout_tax as base
from test_commerce_checkout_catalog import FOOD, SUPPLY, Erp
from checkout_catalog import ErpProducts
from checkout_tax import KEY_ENV, META, issue
from inbox import Inbox, PostgresInventory
from runtime import connect_test
import production_order

SITE = production_order.SITE
WEBHOOK = 'synthetic-admission-webhook-secret'
QUOTE_KEY = 'synthetic-quote-signature-key-independent'
WARNINGS = ['tax_unverified', 'tax_not_enforced', 'visibility_undeclared', 'woo_not_published', 'erp_content_draft']


@unittest.skipUnless(os.environ.get('COMMERCE_STAGING_ONLY') == '1' and os.environ.get('COMMERCE_INBOX_DSN'),
                     'requires the disposable commerce PostgreSQL service')
class CheckoutAdmissionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        dsn = os.environ['COMMERCE_INBOX_DSN']
        source = connect_test(dsn)
        with source() as db:
            name = db.execute('SELECT current_database()').fetchone()[0]
        if name == 'commerce_integration_test':
            raise ValueError('This suite copies the prepared database and needs a different source')
        cls.admin = psycopg.connect(dsn, dbname='postgres', autocommit=True)
        cls.admin.execute('DROP DATABASE IF EXISTS commerce_integration_test')
        cls.admin.execute(f'CREATE DATABASE commerce_integration_test TEMPLATE "{name}"')
        cls.addClassCleanup(cls.admin.close)
        cls.addClassCleanup(cls.admin.execute, 'DROP DATABASE IF EXISTS commerce_integration_test WITH (FORCE)')
        cls.connect = staticmethod(connect_test(
            psycopg.conninfo.make_conninfo(dsn, dbname='commerce_integration_test')))
        with cls.connect() as db:
            db.execute((base.ROOT / 'integrations/commerce/inbox.sql').read_text())
            cls.location = db.execute("""INSERT INTO locations(name,active,type)
                VALUES('Admission synthetic',true,'Storage') RETURNING nocopk""").fetchone()[0]

    def setUp(self):
        self.order, self.checkout, self.rule, self.draft = base.fixtures()
        self.tax = self.checkout['channel_tax_policy']
        self.tax['site_key'] = SITE
        self.rule['classes']['cultivation_supply'] = {'rate_ids': ['3']}
        for number in range(1, 24):
            self.checkout['mappings'][str(100 + number)] = dict(
                erp_item_code=f'OLD-{number}', sku=f'OLD-{number}', ecommerce_id=100 + number)
        self.erp_products, self.staged = Erp(), {}
        self.catalog = ErpProducts('https://erp.example.test', 'token synthetic', SITE,
                                   call=self.erp_products, clock=lambda: 0)
        environment = {KEY_ENV: base.SECRET, 'COMMERCE_CHANNEL_TAX_EVIDENCE_KEY': QUOTE_KEY,
                       'ERP_AUTHORIZATION': 'token synthetic', 'CLOVER_LIVE_MERCHANT_ID': 'synthetic-merchant',
                       'CLOVER_LIVE_PRIVATE_KEY': 'synthetic', 'COMMERCE_CAPTURE_EVIDENCE_KEY': 'synthetic'}
        for patcher in (patch.dict(os.environ, environment),
                        patch.object(production_order, 'request_erp_customer', self.stage),
                        # Card evidence is not simulated: only its call is observed.
                        patch.object(production_order, 'CloverSandboxEvidence'),
                        patch.object(production_order, 'reconcile_capture', return_value={'status': 'not_exercised'})):
            patcher.start()
            self.addCleanup(patcher.stop)
        production_order.CloverSandboxEvidence.return_value.merchant = 'synthetic-merchant'
        self.inbox = Inbox(self.connect)
        self.mp = PostgresInventory(self.connect, 'erp.danks.store', production=True)
        self.config = dict(
            catalog_mode='dynamic_reviewed', mode='review', enabled=True, automation_enabled=True, automatic_capture=True,
            not_before_gmt=base.DAY + 'T00:00:00', site_key=SITE,
            channel_tax_policy=self.tax, draft_policy=self.draft,
            routine_order_policy=dict(enabled=True, version=1, policy_id='synthetic-routine', merchant_id='synthetic-merchant',
                                      tax_policy_id=self.tax['policy_id'],
                                      posting_date_basis='same_utc_checkout_and_paid_day'))

    def stage(self, url, authorization, method, body):
        """ERPNext's order boundary: the real evidence check with the reviews ERPNext holds."""
        payload = json.loads(body['payload'])
        event, draft, quote = payload['event'], payload['reviewed_draft'], payload['event']['tax_quote']
        signed = json.dumps(quote, sort_keys=True, separators=(',', ':')).encode()
        self.assertEqual(payload['channel_tax_signature'], hmac.digest(QUOTE_KEY.encode(), signed, 'sha256').hex())
        for item, review in (quote.get('item_tax') or {}).items():
            self.assertEqual(review, self.erp_products.items[item]['review'])
        classes = {**self.tax['item_classes'],
                   **{item: row['commercial_class'] for item, row in (quote.get('item_tax') or {}).items()}}
        base.validate_channel_evidence(quote, event, draft, self.tax, classes, checkout_key=base.SECRET)
        if payload.get('preflight'):
            return {'message': {'status': 'validated'}}
        name = self.staged.setdefault(event['external_order_id'], f"SYNTHETIC-SO-{event['external_order_id']}")
        return {'message': {'sales_order': name}}

    def product(self, woo_id, *, stock, review):
        """What the publishing page leaves behind: stock, one active mapping, one ERPNext classification."""
        code = f'SYN-{woo_id}'
        with self.connect() as db:
            item = db.execute("""INSERT INTO items(item_id,name,category,active) VALUES(%s,%s,'grain',true)
                RETURNING nocopk""", (code, code)).fetchone()[0]
            for _ in range(stock):
                db.execute('INSERT INTO products(item_id,storage_location_id,use_by) VALUES(%s,%s,CURRENT_DATE+30)',
                           (item, self.location))

            def operator(**fields):
                return db.execute('SELECT public.mp_catalog_operator(%s::jsonb)', (json.dumps(dict(
                    fields, operator='synthetic-operator', reason='Synthetic')),)).fetchone()[0]
            created = operator(action='create_draft', name=code, item_id=item, status='Sterilized',
                               provider='woocommerce', site_key=SITE, external_sku=code,
                               external_product_id=str(woo_id), erp_item_code=code, source_key=f'src:{woo_id}')
            mapping = created['ecommerce_id']
            operator(action='activate', ecommerce_id=mapping, expected_revision=created['revision'],
                     confirmed_live_impact=True, acknowledged_warnings=WARNINGS)
        self.erp_products.add(woo_id, code, code, review, ecommerce_id=mapping)
        return mapping, code

    def available(self, mapping):
        with self.connect() as db:
            return db.execute('SELECT available_quantity FROM mp_commerce_inventory() WHERE ecommerce_id=%s',
                              (mapping,)).fetchone()[0]

    def checkout_order(self, order_id, woo_id, code):
        order = copy.deepcopy(self.order)
        order.update(id=order_id, number=str(order_id))
        order['line_items'][0].update(product_id=woo_id, sku=code)
        proof = issue(json.dumps(order).encode(), self.checkout, base.SECRET, base.NOW, catalog=self.catalog)
        order.update(payment_method='clover_payments', transaction_id=f'synthetic-{order_id}',
                     date_paid_gmt=base.DAY + 'T12:00:01', meta_data=[dict(key=META, value=json.dumps(proof))])
        return order

    def deliver(self, order, status, modified='T12:00:02'):
        raw = json.dumps(dict(order, status=status, date_modified_gmt=base.DAY + modified)).encode()
        signature = base64.b64encode(hmac.digest(WEBHOOK.encode(), raw, hashlib.sha256)).decode()
        return self.inbox.receive(raw, signature, secrets=[WEBHOOK], site=SITE, unpaid_pilot=True)

    def last_error(self, order_id):
        with self.connect() as db:
            return db.execute("""SELECT d.last_error FROM commerce_delivery d JOIN commerce_inbox i
                USING(provider,site_key,event_id) WHERE i.external_order_id=%s
                ORDER BY i.revision DESC LIMIT 1""", (str(order_id),)).fetchone()[0]

    def test_new_products_are_reserved_exactly_once(self):
        for woo_id, review in ((252, SUPPLY), (253, FOOD)):
            with self.subTest(woo_id):
                mapping, code = self.product(woo_id, stock=4, review=review)
                order = self.checkout_order(5000 + woo_id, woo_id, code)
                self.deliver(order, 'processing')
                production_order.cycle(self.inbox, self.mp, self.config)
                self.assertIsNone(self.last_error(order['id']))
                self.assertEqual(self.available(mapping), 3)
                with self.connect() as db:
                    self.assertEqual(db.execute("""SELECT sales_order FROM mp_commerce_erp_links
                        WHERE external_order_id=%s""", (str(order['id']),)).fetchall(),
                        [(f"SYNTHETIC-SO-{order['id']}",)])
                self.assertTrue(self.deliver(order, 'processing')['duplicate'])
                self.deliver(order, 'processing', 'T12:05:00')  # A later edit of the same order
                production_order.cycle(self.inbox, self.mp, self.config)
                self.assertEqual(self.available(mapping), 3)
        self.assertEqual(len(self.checkout['mappings']), 24)

    def test_unpaid_and_failed_payments_reserve_nothing(self):
        mapping, code = self.product(254, stock=2, review=SUPPLY)
        for order_id, status in ((5301, 'pending'), (5302, 'failed')):
            with self.subTest(status):
                self.deliver(self.checkout_order(order_id, 254, code), status)
                production_order.cycle(self.inbox, self.mp, self.config)
                self.assertEqual(self.available(mapping), 2)
                self.assertNotIn(str(order_id), self.staged)
        self.assertEqual(self.last_error(5302), 'routine_exception_review')

    def test_order_beyond_stock_is_held(self):
        mapping, code = self.product(255, stock=1, review=SUPPLY)
        for order_id in (5401, 5402):
            self.deliver(self.checkout_order(order_id, 255, code), 'processing')
        production_order.cycle(self.inbox, self.mp, self.config)
        self.assertEqual(self.available(mapping), 0)
        self.assertEqual({self.last_error(5401), self.last_error(5402)}, {None, 'inventory_review'})

    def test_product_without_mushroomprocess_stock_is_held_without_a_mapping(self):
        self.erp_products.add(300, 'MUG', 'MUG', SUPPLY)
        self.deliver(self.checkout_order(5501, 300, 'MUG'), 'processing')
        production_order.cycle(self.inbox, self.mp, self.config)
        self.assertEqual(self.last_error(5501), 'item_unmapped')
        with self.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM ecommerce WHERE external_sku='MUG'").fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
