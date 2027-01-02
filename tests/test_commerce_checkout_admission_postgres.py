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
from customer_signals import ERPRequestError
from inbox import Inbox, PostgresInventory
from runtime import connect_test
from payment_processors import ProcessorAdapter
import cash_orders
import payment_reconciliation
import production_order

SITE = production_order.SITE
WEBHOOK = 'synthetic-admission-webhook-secret'
QUOTE_KEY = 'synthetic-quote-signature-key-independent'
CASH_KEY = 'synthetic-cash-receipt-key-independent'
WARNINGS = ['tax_unverified', 'tax_not_enforced', 'visibility_undeclared', 'woo_not_published', 'erp_content_draft']


class Simulated(ProcessorAdapter):
    processor, environment, capabilities = 'simulated', 'production', frozenset({'evidence'})

    def __init__(self, site, merchant, environ):
        self.site, self.merchant = site, merchant

    def evidence(self, order, *, reviewed_order):
        return dict(processor=self.processor, provider_environment=self.environment, merchant_id=self.merchant,
                    site_key=self.site, external_order_id=order['external_order_id'], verification='verified_adapter',
                    state='captured', payment_id=order['processor_payment_id'], currency=order['currency'],
                    captured_amount=order['total'], refunded_amount='0.00')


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
        self.erp_products, self.staged, self.posted = Erp(), {}, {}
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
        if '.routine_cash.' in url:
            return {'message': self.post_cash(url.rpartition('.')[2], payload, body)}
        if '.clover_payment.' in url:
            return {'message': self.post_card(url.rpartition('.')[2], payload, body)}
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
        paid = next((row for row in self.posted.values() if row['sales_order'] == name), {})
        return {'message': {'sales_invoice': None, 'payment_entry': None, **paid, 'sales_order': name}}

    def post_card(self, method, packet, body):
        """ERPNext's card boundary for a second processor. The native documents are covered by the ERPNext suite."""
        signed = json.dumps(packet, sort_keys=True, separators=(',', ':')).encode()
        self.assertEqual(body['signature'], hmac.digest(b's' * 40, signed, 'sha256').hex())
        self.card_calls.append(method)
        order = packet['external_order_id']
        if method == 'reconcile_capture':
            self.posted[order] = dict(sales_order=self.staged[order], sales_invoice='SYNTHETIC-SI-' + order,
                                      payment_entry='SYNTHETIC-PE-' + order)
        return self.posted.get(order, {'status': 'not_posted'})

    def post_cash(self, method, receipt, body):
        """ERPNext's cash boundary. The native documents are covered by the ERPNext suite."""
        signed = json.dumps(receipt, sort_keys=True, separators=(',', ':')).encode()
        self.assertEqual(body['signature'], hmac.digest(CASH_KEY.encode(), signed, 'sha256').hex())
        self.cash_calls.append(method)
        if self.erp_failures:
            raise self.erp_failures.pop()
        if method == 'post_receipt':
            order = receipt['external_order_id']
            self.assertEqual(receipt['sales_order'], self.staged[order])
            self.posted[receipt['receipt_id']] = dict(
                sales_order=receipt['sales_order'], sales_invoice='SYNTHETIC-SI-' + order, payment_entry='SYNTHETIC-PE-' + order)
        return self.posted.get(receipt['receipt_id'], {'status': 'not_posted'})

    def project(self, origin, authorization, method, path, payload=None, destination=None):
        self.assertEqual((origin, authorization, method), ('https://dankmushrooms.net', 'synthetic-woo', 'POST'))
        if self.woo_failures:
            raise self.woo_failures.pop()
        self.projected.append((path, payload))
        return {'status': 'recorded'}

    def enable_cash(self, *methods):
        self.cash_calls, self.posted, self.projected, self.erp_failures, self.woo_failures = [], {}, [], [], []
        self.config.update(cash_orders_enabled=True, woo_origin='https://dankmushrooms.net')
        self.config['routine_order_policy']['cash'] = dict(
            enabled=True, deferred_methods=list(methods), review_reference='SYNTHETIC-CASH-REVIEW')
        for patcher in (patch.dict(os.environ, COMMERCE_CASH_EVIDENCE_KEY=CASH_KEY, WOO_MP_AUTHORIZATION='synthetic-woo'),
                        patch.object(production_order, 'woo_request', self.project)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def cash_order(self, order_id, woo_id, code, **changes):
        """An order whose tax is verified while nothing is paid. Processing carries no payment date."""
        order = copy.deepcopy(self.order)
        order.update(id=order_id, number=str(order_id), tender='cash', **changes)
        order['line_items'][0].update(product_id=woo_id, sku=code)
        proof = issue(json.dumps(order).encode(), self.checkout, base.SECRET, base.NOW, catalog=self.catalog)
        order.pop('tender')
        order.update(payment_method='cod', transaction_id='', meta_data=[dict(key=META, value=json.dumps(proof))])
        return order

    def cycle(self):
        return production_order.cycle(self.inbox, self.mp, self.config)

    def state(self, order_id):
        with self.connect() as db:
            return db.execute('SELECT public.mp_commerce_cash_state(%s,%s)', (SITE, str(order_id))).fetchone()[0]

    def receive(self, order_id, amount='10.50'):
        with self.connect() as db:
            return db.execute('SELECT public.mp_commerce_receive_cash(%s::jsonb)', (json.dumps(dict(
                provider='woocommerce', site_key=SITE, external_order_id=str(order_id), amount=amount, currency='USD',
                cash_received=True, operator='synthetic-operator')),)).fetchone()[0]

    def due_now(self):
        with self.connect() as db:
            db.execute('UPDATE mp_commerce_cash_receipts SET next_attempt_at=now()')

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

    def qualify_simulated(self):
        patcher = patch.multiple(production_order.card_processors, QUALIFIED={'simulated': Simulated})
        for each in (patcher, patch.dict(os.environ, COMMERCE_CAPTURE_EVIDENCE_KEY_SIMULATED='s' * 40)):
            each.start()
            self.addCleanup(each.stop)

    def accept_simulated(self, merchant='synthetic-second'):
        """MushroomProcess migration 118 lists the account. An older schema gets only the answer, not the ability."""
        with self.connect() as db:
            installed = db.execute("SELECT to_regclass('public.mp_commerce_capture_accounts')").fetchone()[0]
            if installed:
                db.execute("""INSERT INTO mp_commerce_capture_accounts(processor,provider_environment,merchant_id,enabled,
                    review_reference) VALUES('simulated','production',%s,true,'SYNTHETIC')""", (merchant,))
                undo = 'DELETE FROM mp_commerce_capture_accounts'
            else:
                db.execute("""CREATE FUNCTION public.mp_commerce_capture_processors() RETURNS text[]
                    LANGUAGE sql AS $$ SELECT ARRAY['clover','simulated'] $$""")
                undo = 'DROP FUNCTION public.mp_commerce_capture_processors()'

        def clean():
            with self.connect() as db:
                db.execute(undo)
        self.addCleanup(clean)
        return bool(installed)

    def pay_with_simulated(self, order_id, woo_id, merchant='synthetic-second'):
        """The worker's whole path for one order, with only the processor and ERPNext simulated."""
        self.card_calls = []
        self.config['routine_order_policy']['processors'] = {
            'simulated': dict(gateway='simulated_cards', merchant_id='synthetic-second')}
        self.qualify_simulated()
        installed = self.accept_simulated(merchant)
        patcher = patch.object(production_order, 'reconcile_capture', payment_reconciliation.reconcile_capture)
        patcher.start()
        self.addCleanup(patcher.stop)
        _, code = self.product(woo_id, stock=2, review=SUPPLY)
        order = dict(self.checkout_order(order_id, woo_id, code), payment_method='simulated_cards')
        self.deliver(order, 'processing')
        return installed, order, self.cycle()

    def recorded(self, order_id):
        with self.connect() as db:
            return db.execute("""SELECT o.reservation_confirmed, l.payment_entry,
                (SELECT count(*) FROM mp_commerce_payment_matches m WHERE m.external_order_id=o.external_order_id)
                FROM mp_commerce_orders o LEFT JOIN mp_commerce_erp_links l USING(provider,site_key,external_order_id)
                WHERE o.external_order_id=%s""", (str(order_id),)).fetchone()

    def test_second_processor_payment_is_posted_and_matched_once(self):
        installed, order, outcome = self.pay_with_simulated(5471, 257)
        if not installed:  # Without migration 118 the ledger refuses, and ERPNext must not have been asked to post.
            self.assertIn(dict(order_id='5471', worked=True, capture='routine_financial_review'), outcome)
            self.assertEqual((self.card_calls, self.recorded(5471)), ([], (False, None, 0)))
            return
        self.assertIn(dict(order_id='5471', worked=True, capture='confirmed'), outcome)
        self.assertEqual(self.card_calls.count('reconcile_capture'), 1)
        self.assertEqual(self.recorded(5471), (True, 'SYNTHETIC-PE-5471', 1))
        self.deliver(order, 'processing', 'T12:05:00')  # A later edit of the same paid order
        self.cycle()
        self.assertEqual(self.card_calls.count('reconcile_capture'), 1)
        self.assertEqual(self.recorded(5471), (True, 'SYNTHETIC-PE-5471', 1))

    def test_a_payment_the_ledger_refuses_is_not_posted(self):
        _, _, outcome = self.pay_with_simulated(5472, 258, merchant='synthetic-other')
        self.assertIn(dict(order_id='5472', worked=True, capture='routine_financial_review'), outcome)
        self.assertEqual((self.card_calls, self.recorded(5472)), ([], (False, None, 0)))

    def test_second_processor_waits_for_mushroomprocess_and_keeps_changed_tenders_held(self):
        self.config['routine_order_policy']['processors'] = {
            'simulated': dict(gateway='simulated_cards', merchant_id='synthetic-second')}
        self.qualify_simulated()
        mapping, code = self.product(256, stock=3, review=SUPPLY)
        waiting = dict(self.checkout_order(5451, 256, code), payment_method='simulated_cards')
        self.deliver(waiting, 'processing')
        self.assertIn(dict(processor='simulated', capture='inventory_cannot_match'), self.cycle())
        self.assertEqual((self.last_error(5451), self.available(mapping)), ('gateway_review', 3))
        self.assertNotIn('5451', self.staged)

        self.accept_simulated()
        self.deliver(dict(self.checkout_order(5452, 256, code), payment_method='simulated_cards'), 'processing')
        self.assertIn(dict(order_id='5452', worked=True, capture='not_exercised'), self.cycle())
        self.assertEqual((self.last_error(5452), self.available(mapping)), (None, 2))
        self.assertIsInstance(production_order.reconcile_capture.call_args.args[3], Simulated)

        # An admitted Clover order whose payment method changes is held, not moved to the other processor.
        changed = self.checkout_order(5453, 256, code)
        self.deliver(changed, 'processing')
        self.cycle()
        self.deliver(dict(changed, payment_method='simulated_cards'), 'processing', 'T12:05:00')
        self.cycle()
        self.assertEqual((self.last_error(5453), self.available(mapping)), ('gateway_review', 1))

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

    def test_deferred_cash_order_is_prepared_unpaid_then_paid_once(self):
        self.enable_cash('flat_rate:17')
        mapping, code = self.product(260, stock=3, review=SUPPLY)
        order = self.cash_order(5601, 260, code)
        self.deliver(order, 'processing')
        self.assertEqual(self.cycle(), [dict(order_id='5601', worked=True, capture='cash_deferred')])
        state = self.state(5601)
        self.assertEqual((state['preparation_released'], state['amount_due'], state['deferred']['shipping_method']),
                         (True, '10.50', 'flat_rate:17'))
        self.assertEqual(self.available(mapping), 2)
        # Duplicate and later unpaid revisions neither pay nor release anything twice.
        self.assertTrue(self.deliver(order, 'processing')['duplicate'])
        self.deliver(order, 'processing', 'T12:05:00')
        self.cycle()
        self.assertEqual((self.cash_calls, self.projected, self.available(mapping)), ([], [], 2))
        ledger = production_order.order_ledger(self.mp, ('woocommerce', SITE, '5601'))
        self.assertEqual((ledger['reservation_confirmed'], ledger['sales_invoice'], ledger['payment_entry']), (True, None, None))

        self.receive(5601)
        self.assertIn(dict(order_id='5601', cash='accounted'), self.cycle())
        receipt = self.state(5601)['receipt']
        self.assertEqual(self.projected, [('/orders/5601/cash-receipt', dict(
            receipt_id=receipt['receipt_id'], amount='10.50', currency='USD'))])
        self.assertEqual(self.cash_calls, ['read_receipt', 'post_receipt', 'read_receipt'])
        self.assertIsNotNone(receipt['woo_acknowledged_at'])
        self.assertEqual(production_order.order_ledger(self.mp, ('woocommerce', SITE, '5601'))['payment_entry'],
                         'SYNTHETIC-PE-5601')
        # WooCommerce now reports the payment date. That is not a second payment.
        self.deliver(dict(order, date_paid_gmt=base.DAY + 'T18:00:00'), 'processing', 'T18:00:01')
        self.cycle()
        self.assertIsNone(self.last_error(5601))
        self.assertEqual((len(self.cash_calls), len(self.projected), self.available(mapping)), (3, 1, 2))

    def test_hyphenated_local_delivery_and_pickup_defer_while_other_methods_wait(self):
        self.rule['shipping_methods'] = ['flat_rate:17', 'szbd-shipping-method:5', 'szbd-shipping-method:6']
        self.tax['pickup'] = {'pickup_location:0': {
            **self.rule, 'origin': self.order['shipping'], 'shipping_methods': ['pickup_location:0']}}
        self.enable_cash('pickup_location:0', 'szbd-shipping-method:5')
        mapping, code = self.product(265, stock=5, review=SUPPLY)

        local_ok = self.cash_order(
            5610, 265, code,
            shipping_lines=[dict(self.order['shipping_lines'][0], method_id='szbd-shipping-method', instance_id=5)],
        )
        pickup_ok = self.cash_order(
            5611, 265, code,
            total='8.40', total_tax='0.40', shipping_total='0.00', shipping_tax='0.00',
            pickup_origin=self.order['shipping'],
            shipping_lines=[dict(id=2, method_id='pickup_location', instance_id=0,
                                 total='0.00', total_tax='0.00', taxes=[])],
            tax_lines=[dict(rate_id=3, tax_total='0.40', shipping_tax_total='0.00')],
        )
        local_other_instance = self.cash_order(
            5612, 265, code,
            shipping_lines=[dict(self.order['shipping_lines'][0], method_id='szbd-shipping-method', instance_id=6)],
        )
        parcel_unapproved = self.cash_order(5613, 265, code)

        for order in (local_ok, pickup_ok, local_other_instance, parcel_unapproved):
            self.deliver(order, 'processing')
        rows = self.cycle()
        outcomes = {row['order_id']: row for row in rows if row.get('order_id') in ('5610', '5611', '5612', '5613')}
        self.assertEqual(outcomes, {
            '5610': dict(order_id='5610', worked=True, capture='cash_deferred'),
            '5611': dict(order_id='5611', worked=True, capture='cash_deferred'),
            '5612': dict(order_id='5612', worked=True, capture='awaiting_cash_receipt'),
            '5613': dict(order_id='5613', worked=True, capture='awaiting_cash_receipt'),
        })
        self.assertEqual((self.state(5610)['preparation_released'], self.state(5610)['deferred']['shipping_method']),
                         (True, 'szbd-shipping-method:5'))
        self.assertEqual((self.state(5611)['preparation_released'], self.state(5611)['deferred']['shipping_method']),
                         (True, 'pickup_location:0'))
        self.assertEqual((self.state(5612)['preparation_released'], self.state(5612)['deferred']), (False, None))
        self.assertEqual((self.state(5613)['preparation_released'], self.state(5613)['deferred']), (False, None))
        self.assertEqual(self.available(mapping), 1)

    def test_refused_cash_posting_is_visible_and_resumes_with_the_same_receipt(self):
        self.enable_cash('flat_rate:17')
        mapping, code = self.product(266, stock=2, review=SUPPLY)
        self.deliver(self.cash_order(5620, 266, code), 'processing')
        self.cycle()
        with self.connect() as db:
            collected = db.execute('SELECT public.mp_commerce_collect_cash(%s::jsonb)', (json.dumps(dict(
                site_key=SITE, external_order_id='5620', expected_due='10.50', tendered='20.00', cash_received=True,
                change_returned=True, operator='driver@example.test')),)).fetchone()[0]
        self.assertTrue(collected['ok'], collected)
        self.erp_failures.append(ERPRequestError(
            endpoint='rootedops_commerce.routine_cash.post_receipt', operation='post_receipt', status=403,
            classification='permission', correlation='synthetic', retryable=False, missing=['Sales Invoice:submit']))
        self.assertIn(dict(order_id='5620', cash='erp:permission:sales_invoice:submit'), self.cycle())
        state = self.state(5620)
        self.assertEqual((state['collection'], state['accounting'], state['receipt']['tendered'], state['receipt']['change_given']),
                         ('collected', 'needs_administrator', '20.00', '9.50'))
        self.assertEqual(self.posted, {})
        # Not due before its next attempt; resuming makes it due now and keeps the receipt.
        self.assertFalse([row for row in self.cycle() if 'cash' in row])
        cash_orders.resume(self.mp, SITE, '5620', 'administrator', 'Permission repaired')
        self.assertIn(dict(order_id='5620', cash='accounted'), self.cycle())
        after = self.state(5620)
        self.assertEqual((after['accounting'], after['receipt']['receipt_id']), ('complete', state['receipt']['receipt_id']))
        self.assertEqual((len(self.posted), len(self.projected), self.available(mapping)), (1, 1, 1))

    def test_order_returns_from_on_hold_and_can_still_be_paid(self):
        self.enable_cash('flat_rate:17')
        mapping, code = self.product(264, stock=1, review=SUPPLY)
        order = self.cash_order(5607, 264, code, status='processing', created_via='admin')
        self.deliver(order, 'processing')
        self.cycle()
        self.deliver(order, 'on-hold', 'T13:00:00')
        self.cycle()
        with self.assertRaisesRegex(Exception, 'admitted and Processing'):
            self.receive(5607)
        self.deliver(order, 'processing', 'T14:00:00')
        self.cycle()
        self.assertIsNone(self.last_error(5607))
        self.assertEqual((self.state(5607)['preparation_released'], self.available(mapping)), (True, 0))
        self.receive(5607)
        self.assertIn(dict(order_id='5607', cash='accounted'), self.cycle())
        # Turned off, a finished or open cash order is not picked again and leaves room for other orders.
        self.deliver(order, 'processing', 'T15:00:00')
        self.config['cash_orders_enabled'] = False
        self.cycle()
        self.assertEqual(self.cycle(), [])

    def test_cash_already_received_and_other_methods_wait_for_the_receipt(self):
        self.enable_cash('pickup_location:0')
        mapping, code = self.product(261, stock=2, review=SUPPLY)
        # An administrator's order may already be Processing when its tax is verified.
        self.deliver(self.cash_order(5602, 261, code, status='processing', created_via='admin'), 'processing')
        self.assertEqual(self.cycle(), [dict(order_id='5602', worked=True, capture='awaiting_cash_receipt')])
        self.assertEqual((self.state(5602)['preparation_released'], self.available(mapping)), (False, 1))
        with self.assertRaisesRegex(Exception, 'Exact positive order amount'):
            self.receive(5602, '5.00')
        self.receive(5602)
        self.woo_failures = [RuntimeError('unavailable')]
        self.erp_failures = [ERPRequestError(endpoint='x', operation='x', status=503, classification='http_error',
                                             correlation='c', retryable=True)]
        self.assertIn(dict(order_id='5602', cash='erp:http_error'), self.cycle())
        self.assertEqual((self.state(5602)['preparation_released'], self.cycle()), (False, []))
        self.due_now()
        self.assertIn(dict(order_id='5602', cash='woo_error'), self.cycle())
        self.assertTrue(self.state(5602)['preparation_released'])  # ERPNext holds the payment already.
        self.due_now()
        posts = self.cash_calls.count('post_receipt')
        self.assertIn(dict(order_id='5602', cash='accounted'), self.cycle())
        self.assertEqual((self.cash_calls.count('post_receipt'), len(self.projected)), (posts, 1))

    def test_cancelled_cash_order_releases_stock_and_posts_nothing(self):
        self.enable_cash('flat_rate:17')
        mapping, code = self.product(262, stock=1, review=SUPPLY)
        order = self.cash_order(5603, 262, code)
        self.deliver(order, 'processing')
        self.cycle()
        self.assertEqual(self.available(mapping), 0)
        # The cancellation still arrives after cash orders are turned off.
        self.config['cash_orders_enabled'] = False
        self.deliver(order, 'cancelled', 'T13:00:00')
        self.cycle()
        self.assertEqual((self.available(mapping), self.last_error(5603)), (1, 'routine_exception_review'))
        with self.assertRaisesRegex(Exception, 'admitted and Processing'):
            self.receive(5603)
        # An older Processing notification that arrives late does not take the stock again.
        self.config['cash_orders_enabled'] = True
        self.deliver(order, 'processing', 'T12:30:00')
        self.cycle()
        self.assertEqual((self.available(mapping), self.cash_calls), (1, []))

    def test_cash_is_refused_while_off_and_without_its_own_tax_evidence(self):
        mapping, code = self.product(263, stock=2, review=SUPPLY)
        self.deliver(self.cash_order(5604, 263, code), 'processing')
        self.cycle()  # One refused order must not stop the cycle.
        self.assertEqual(self.last_error(5604), 'cash_tender_review')
        self.enable_cash('flat_rate:17')
        card = self.checkout_order(5605, 263, code)
        self.deliver(dict(card, payment_method='cod', transaction_id=''), 'processing')
        self.deliver(dict(self.cash_order(5606, 263, code), payment_method='clover_payments', transaction_id='synthetic-x',
                          date_paid_gmt=base.DAY + 'T12:00:01'), 'processing')
        self.cycle()
        self.assertEqual({self.last_error(5605), self.last_error(5606)}, {'tax_evidence_unavailable'})
        self.assertEqual(self.available(mapping), 2)


if __name__ == '__main__':
    unittest.main()
