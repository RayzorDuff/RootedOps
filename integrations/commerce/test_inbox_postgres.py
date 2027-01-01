"""Native integration tests; invoked only with a disposable commerce_test DSN."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
import os
import subprocess
from threading import Thread
import time
from wsgiref.simple_server import make_server
from pathlib import Path
import unittest
from inbox import Inbox, PostgresInventory, ReviewedERP, application, deliver_one, reconcile_order
from runtime import connect_test

class NativeInboxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.connect=staticmethod(connect_test(os.environ['COMMERCE_INBOX_DSN']))
        with cls.connect() as db:
            if db.execute('SELECT EXISTS(SELECT 1 FROM products) OR EXISTS(SELECT 1 FROM lots) OR EXISTS(SELECT 1 FROM mp_commerce_orders)').fetchone()[0]:
                raise ValueError('Native fixture suite requires an empty disposable database')
            db.execute(Path(__file__).with_name('inbox.sql').read_text())
            db.execute('CREATE TABLE erp_draft_probe(source_key text PRIMARY KEY)')
            cls.item=db.execute("INSERT INTO items(item_id,name,category,active) VALUES('INBOX-SYNTHETIC','Synthetic','grain',true) RETURNING nocopk").fetchone()[0]
            loc=db.execute("INSERT INTO locations(name,active,type) VALUES('Inbox synthetic',true,'Storage') RETURNING nocopk").fetchone()[0]
            cls.storage=loc
            db.execute('INSERT INTO products(item_id,storage_location_id,use_by) VALUES(%s,%s,CURRENT_DATE+1),(%s,%s,CURRENT_DATE+1)',(cls.item,loc,cls.item,loc))
            cls.ecommerce=db.execute("INSERT INTO ecommerce(name,item_id,provider,site_key,external_sku,erp_item_code,sync_enabled,status) VALUES('Inbox synthetic',%s,'woocommerce','synthetic','SYN-1','ERP-SYN-1',true,'Sterilized') RETURNING nocopk",(cls.item,)).fetchone()[0]
    def setUp(self):
        with self.connect() as db:
            for table in ['mp_commerce_shipped_products','mp_commerce_shipments','commerce_operator_decisions','commerce_delivery','commerce_inbox','erp_draft_probe','mp_commerce_erp_links','mp_commerce_payment_matches','mp_commerce_events','mp_commerce_reservations','mp_commerce_orders']:
                db.execute('DELETE FROM '+table)
            db.execute('UPDATE products SET storage_location_id=%s WHERE item_id=%s',(self.storage,self.item))
            db.execute("UPDATE ecommerce SET external_sku='SYN-1', external_product_id=NULL WHERE nocopk=%s",
                       (self.ecommerce,))
        self.inbox=Inbox(self.connect);self.mp=PostgresInventory(self.connect)
    def receive(self, **changes):
        order={'id':10,'status':'processing','currency':'USD','total':'12.00','date_modified_gmt':'2026-10-30T10:00:00',
            'payment_method':'clover_test','transaction_id':'fixture-capture','line_items':[{'id':1,'product_id':1,'variation_id':0,'sku':'SYN-1','quantity':1}],'refunds':[]}
        order.update(changes)
        raw=json.dumps(order).encode()
        secret='synthetic-native-webhook-fixture-secret'
        signature=base64.b64encode(hmac.digest(secret.encode(),raw,'sha256')).decode()
        return self.inbox.receive(raw,signature,secrets=[secret],site='synthetic',
            mappings={'1':{'sku':'SYN-1','ecommerce_id':self.ecommerce,'erp_item_code':'ERP-SYN-1'}},gateways={'clover_test':'clover'})
    def test_customer_receipt_is_durable_and_excluded_from_order_claims(self):
        from customer_signals import ACTION, PROVIDER
        raw = json.dumps(dict(action=ACTION, arg=dict(id=12, scope='account',
                        event='a23c14be-23ad-4b5a-97c2-fdf7944ed25b', digest='a'*64))).encode()
        secret = 'synthetic-native-customer-webhook-secret'
        signature = base64.b64encode(hmac.digest(secret.encode(), raw, 'sha256')).decode()
        kwargs = dict(secrets=[secret], site='shop-test2.danks.store')
        self.assertFalse(self.inbox.receive_customer(raw, signature, **kwargs)['duplicate'])
        self.assertTrue(self.inbox.receive_customer(raw, signature, **kwargs)['duplicate'])
        self.assertIsNone(self.inbox.claim())
        self.assertIsNone(self.inbox.claim(provider=PROVIDER, site='another-store'))
        claim = self.inbox.claim(provider=PROVIDER, site=kwargs['site'])
        self.assertEqual(claim['payload']['id'], 12)

    def test_concurrent_receipt_and_lost_erp_response(self):
        with ThreadPoolExecutor(2) as pool:results=list(pool.map(lambda _:self.receive(),range(2)))
        self.assertEqual(sorted(r['duplicate'] for r in results),[False,True]);calls=[]
        def erp(event,receipt):
            with self.connect() as db:
                db.execute('INSERT INTO erp_draft_probe VALUES(%s) ON CONFLICT DO NOTHING',(event['external_order_id'],))
            calls.append(1)
            if len(calls)==1:raise TimeoutError('synthetic lost response after commit')
            return {'sales_order':'SYNTHETIC-SO'}
        deliver_one(self.inbox,self.mp,erp,retry_seconds=0)
        deliver_one(self.inbox,self.mp,erp,retry_seconds=0)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM mp_commerce_events').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM erp_draft_probe').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT state FROM commerce_delivery').fetchone()[0],'done')
            self.assertEqual(db.execute('SELECT sum(quantity) FROM mp_commerce_reservations').fetchone()[0],1)
    def test_exact_held_receipt_recovery_after_uncertain_erp_response(self):
        from unittest.mock import Mock

        receipt = self.receive()
        key = ('woocommerce', 'synthetic', '10')
        def stage(event, mp_receipt):
            with self.connect() as db:
                db.execute('INSERT INTO erp_draft_probe VALUES(%s) ON CONFLICT DO NOTHING',
                           (event['external_order_id'],))
            return {'sales_order': 'SYNTHETIC-SO'}

        def lose_response(event, mp_receipt):
            stage(event, mp_receipt)
            raise TimeoutError('Synthetic uncertainty after ERP persisted the document')

        deliver_one(self.inbox, self.mp, lose_response, retry_seconds=0)
        self.assertIsNone(self.inbox.claim(site=key[1], order_id=key[2], event_id='f' * 64))
        target = Mock(side_effect=stage)
        self.assertTrue(deliver_one(self.inbox, self.mp, target, site=key[1], order_id=key[2],
                                    event_id=receipt['event_id']))
        target.validate_production.assert_called_once()
        self.assertEqual(self.inbox.order_status(key)[0]['state'], 'done')
        with self.connect() as db:
            for table in ('mp_commerce_events', 'mp_commerce_reservations', 'erp_draft_probe'):
                self.assertEqual(db.execute('SELECT count(*) FROM ' + table).fetchone()[0], 1)

    def test_dead_letter_replay_and_lease_fencing(self):
        received=self.receive();old=self.inbox.claim()
        with self.connect() as db:db.execute("UPDATE commerce_delivery SET lease_until=now()-interval '1 second'")
        new=self.inbox.claim()
        with self.assertRaises(ValueError):self.inbox.record(old,'mp',{'status':'applied'})
        self.inbox.fail(new,'mapping_review',max_attempts=1,retry_seconds=0)
        self.assertEqual(self.inbox.status(),[('dead','mapping_review',1)])
        self.inbox.replay(('woocommerce','synthetic',received['event_id']))
        self.assertEqual(self.inbox.status(),[('pending',None,1)])

    def test_financial_retry_backoff_concurrency_and_restart(self):
        from inbox import FINANCIAL_MAX_ATTEMPTS

        first = self.receive()['event_id']
        second = self.receive(id=11)['event_id']
        key = ('woocommerce', 'synthetic', '10')
        other_key = ('woocommerce', 'synthetic', '11')
        self.assertIsNone(self.inbox.claim_routine_finance(key, first))
        with self.connect() as db:
            db.execute("UPDATE commerce_delivery SET state='done'")
        with ThreadPoolExecutor(2) as pool:
            claims = list(pool.map(lambda _: self.inbox.claim_routine_finance(key, first), range(2)))
        original, = [claim for claim in claims if claim]
        self.assertEqual(original[1], 1)
        self.assertEqual(self.inbox.note_routine_financial_result(key, first, original, retryable=True),
                         'routine_financial_retry')
        self.assertIsNone(self.inbox.claim_routine_finance(key, first))
        status = self.inbox.order_status(key)[0]
        self.assertEqual(status['financial_attempts'], 1)
        self.assertIsNotNone(status['financial_next_attempt_at'])
        self.assertIsNotNone(self.inbox.claim_routine_finance(other_key, second))

        restarted = Inbox(self.connect)
        with self.connect() as db:
            db.execute("UPDATE commerce_delivery SET financial_next_attempt_at=now() WHERE event_id=%s",
                       (first,))
        interrupted = restarted.claim_routine_finance(key, first)
        self.assertEqual(interrupted[1], 2)
        with self.connect() as db:
            db.execute("UPDATE commerce_delivery SET financial_lease_until=now()-interval '1 second', "
                       "financial_attempts=%s WHERE event_id=%s", (FINANCIAL_MAX_ATTEMPTS - 1, first))
        final = restarted.claim_routine_finance(key, first)
        self.assertEqual(final[1], FINANCIAL_MAX_ATTEMPTS)
        restarted.note_routine_financial_result(key, first, interrupted)
        self.assertIsNone(restarted.claim_routine_finance(key, first))
        self.assertEqual(restarted.note_routine_financial_result(key, first, final, retryable=True),
                         'routine_financial_retry_exhausted')
        self.assertIsNone(restarted.claim_routine_finance(key, first))

    def test_checkout_cohort_only_selects_actionable_work(self):
        paid = self.receive()['event_id']
        waiting = self.receive(id=11)['event_id']
        self.receive(id=12)
        cutoff = '2026-01-01T00:00:00Z'
        key = ('woocommerce', 'synthetic', '10')
        with self.connect() as db:
            db.execute("UPDATE commerce_delivery SET state='done' WHERE event_id=%s", (paid,))
            db.execute("""UPDATE commerce_inbox
                              SET payload=payload||'{"channel_tax_evidence":{}}'::jsonb
                            WHERE event_id=%s""", (paid,))
            db.execute("UPDATE commerce_delivery SET next_attempt_at=now()+interval '1 hour' WHERE event_id=%s",
                       (waiting,))
        self.assertEqual(self.inbox.routine_order_ids('synthetic', cutoff, due_only=True), ['10', '12'])
        with self.connect() as db:
            db.execute("""UPDATE commerce_inbox SET payload=payload||'{"payment_processor":"simulated"}'::jsonb
                            WHERE event_id=%s""", (paid,))
        self.assertEqual(self.inbox.routine_order_ids('synthetic', cutoff, due_only=True), ['12'])
        self.assertEqual(self.inbox.routine_order_ids('synthetic', cutoff, due_only=True, processors={'simulated'}),
                         ['10', '12'])
        with self.connect() as db:
            db.execute("""UPDATE commerce_inbox SET payload=payload||'{"payment_processor":"clover"}'::jsonb
                            WHERE event_id=%s""", (paid,))
        claim = self.inbox.claim_routine_finance(key, paid)
        self.assertIsNotNone(claim)
        self.inbox.note_routine_financial_result(key, paid, claim)
        self.assertEqual(self.inbox.routine_order_ids('synthetic', cutoff, due_only=True), ['12'])
        self.assertIsNone(self.inbox.claim_routine_finance(key, paid))

    def test_explicit_financial_reference_refresh_does_not_replay_order(self):
        from types import SimpleNamespace
        self.receive();key=('woocommerce','synthetic','10')
        target=SimpleNamespace(resolve=lambda event:{'sales_order':'SYNTHETIC-SO',
            'sales_invoice':'SYNTHETIC-SI','payment_entry':'SYNTHETIC-PE'})
        with self.assertRaises(ValueError):reconcile_order(self.inbox,self.mp,target,key)
        deliver_one(self.inbox,self.mp,lambda event,mp:{'sales_order':'SYNTHETIC-SO'})
        for _ in range(2):self.assertTrue(reconcile_order(self.inbox,self.mp,target,key)['reconciled'])
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM mp_commerce_events').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT sum(quantity) FROM mp_commerce_reservations').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT sales_invoice,payment_entry FROM mp_commerce_erp_links').fetchone(),('SYNTHETIC-SI','SYNTHETIC-PE'))
            raw=db.execute('SELECT raw_body FROM commerce_inbox').fetchone()[0]
            self.assertEqual(json.loads(raw)['id'],10)


    def pilot_config(self, product_id='1'):
        return dict(pilot_items={'ERP-SYN-1'}, gateways={'': 'manual_unpaid'},
                    mappings={str(product_id): dict(sku='NATIVE-WOO-SYN',
                        ecommerce_id=self.ecommerce, erp_item_code='ERP-SYN-1')})

    def test_rerendered_revision_without_business_change_reuses_the_first_receipt(self):
        first = self.receive(meta_data=[{'id': 1, 'key': '_debug_log_source_pending_deletion', 'value': 'x'}])
        self.assertFalse(first['duplicate'])
        again = self.receive(meta_data=[])  # Woo log cleanup removed internal meta; same revision
        self.assertEqual(again, {'event_id': again['event_id'], 'duplicate': True,
                                 'equivalent_event_id': first['event_id']})
        self.assertNotEqual(again['event_id'], first['event_id'])
        changed = self.receive(status='on-hold')  # business change at the same revision
        self.assertFalse(changed['duplicate'])
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM commerce_inbox').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT count(*) FROM commerce_delivery').fetchone()[0], 2)

    def test_equivalent_receipt_stored_before_the_check_finishes_without_effects(self):
        first = self.receive()
        erp = lambda *_: {'sales_order': 'SYNTHETIC-SO'}
        self.assertTrue(deliver_one(self.inbox, self.mp, erp))
        with self.connect() as db:  # a pre-upgrade receipt of the same revision, business-identical
            db.execute('''INSERT INTO commerce_inbox(provider,site_key,event_id,external_order_id,revision,payload,raw_body)
                SELECT provider,site_key,%s,external_order_id,revision,
                       jsonb_set(payload,'{event_id}',to_jsonb(%s::text)),raw_body||'\n'::bytea
                FROM commerce_inbox WHERE event_id=%s''', ('e' * 64, 'e' * 64, first['event_id']))
            # MP accepted it as an equal-revision duplicate; ERP refused the new quote identity.
            db.execute('''INSERT INTO commerce_delivery(provider,site_key,event_id,state,attempts,last_error,mp_receipt)
                VALUES('woocommerce','synthetic',%s,'dead',1,'erp_staging:http_error','{"status":"duplicate"}')''',
                       ('e' * 64,))
            events = db.execute('SELECT count(*) FROM mp_commerce_events').fetchone()[0]
        self.inbox.replay(('woocommerce', 'synthetic', 'e' * 64))  # administrator exact-receipt replay
        self.assertTrue(deliver_one(self.inbox, self.mp, lambda *_: self.fail('Equivalent receipt reached ERP')))
        with self.connect() as db:
            state, erp_receipt, mp_receipt = db.execute(
                'SELECT state,erp_receipt,mp_receipt FROM commerce_delivery WHERE event_id=%s', ('e' * 64,)).fetchone()
            original = db.execute('SELECT erp_receipt FROM commerce_delivery WHERE event_id=%s',
                                  (first['event_id'],)).fetchone()[0]
            self.assertEqual(db.execute('SELECT count(*) FROM mp_commerce_events').fetchone()[0], events)
        self.assertEqual(state, 'done')
        self.assertEqual(erp_receipt, dict(original, equivalent_event_id=first['event_id']))
        self.assertEqual(mp_receipt, {'status': 'duplicate'})

    def test_retry_blocks_later_snapshot_and_same_second_update_requires_review(self):
        self.receive(status='pending')
        self.receive(status='cancelled')  # distinct source content, same Woo second
        def failed_erp(*_):
            raise TimeoutError('synthetic ERP timeout')
        deliver_one(self.inbox, self.mp, failed_erp, retry_seconds=30)
        self.assertFalse(deliver_one(self.inbox, self.mp, failed_erp))
        with self.connect() as db:
            db.execute("UPDATE commerce_delivery SET next_attempt_at=now()")
            self.assertEqual(db.execute('SELECT count(*) FROM mp_commerce_events').fetchone()[0], 1)
        erp = lambda *_: {'sales_order': 'SYNTHETIC-SO'}
        deliver_one(self.inbox, self.mp, erp)
        deliver_one(self.inbox, self.mp, lambda *_: self.fail('Conflicted order reached ERP'))
        self.assertEqual(self.inbox.status(), [('dead', 'revision_conflict', 1), ('done', None, 1)])
        self.assertEqual(self.available(), 1)
        self.receive(status='cancelled', date_modified_gmt='2026-10-30T10:00:02')
        deliver_one(self.inbox, self.mp, erp)
        self.assertEqual(self.available(), 2)
        self.receive(status='on-hold', date_modified_gmt='2026-10-30T10:00:01')
        deliver_one(self.inbox, self.mp, lambda *_: self.fail('Stale order reached ERP'))
        self.assertEqual(self.inbox.order_status(('woocommerce', 'synthetic', '10'))[-1]['erp'],
                         {'status': 'stale_skipped'})

    def test_production_claim_selects_only_approved_order(self):
        self.receive(id=9, status='pending')
        self.receive(id=10, status='pending')
        approved = self.inbox.claim(site='synthetic', order_id='10')
        self.assertEqual(approved['payload']['external_order_id'], '10')
        self.assertIsNone(self.inbox.claim(site='synthetic', order_id='10'))
        other = self.inbox.claim(site='synthetic', order_id='9')
        self.assertEqual(other['payload']['external_order_id'], '9')

    def test_production_review_queue_counts_each_order_without_claiming(self):
        self.receive(id=9, status='pending')
        self.receive(id=10, status='pending')
        queue = {row['order_id']: row for row in self.inbox.order_queue('woocommerce', 'synthetic')}
        self.assertEqual(set(queue), {'9', '10'})
        self.assertTrue(all(row['pending'] == 1 and row['leased'] == 0 for row in queue.values()))
        self.assertEqual(self.inbox.latest_order_source(('woocommerce', 'synthetic', '9'))[0]['id'], 9)

    def test_deferred_mapping_review_can_replay_original_receipt(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tests'))
        from test_commerce_order_pilot import fixture, sign, SECRET
        raw = json.dumps(fixture()).encode()
        with self.connect() as db:
            db.execute("UPDATE ecommerce SET external_sku='NATIVE-WOO-SYN', external_product_id='1' WHERE nocopk=%s",
                       (self.ecommerce,))
        config = self.pilot_config()
        denied = dict(config, mappings={})
        erp = ReviewedERP('https://erp-test.danks.store', '', {
            'woocommerce|synthetic|10': {'customer': 'SYN-GUEST'}},
            lambda *_: {'message': {'sales_order': 'SYNTHETIC-SO'}})
        original = self.inbox.receive(raw, sign(raw), site='synthetic',
                                      unpaid_pilot=True, secrets=[SECRET])
        key = ('woocommerce', 'synthetic', '10')
        deliver_one(self.inbox, self.mp, erp, pilot_configs={'synthetic': denied})
        self.assertEqual(self.inbox.order_status(key)[0]['last_error'], 'item_unmapped')
        self.assertEqual(self.available(), 2)
        self.inbox.replay(('woocommerce', 'synthetic', original['event_id']))
        deliver_one(self.inbox, self.mp, erp, pilot_configs={'synthetic': config})
        self.assertEqual(self.inbox.order_status(key)[0]['state'], 'done')
        self.assertTrue(self.inbox.receive(raw, sign(raw), site='synthetic',
                                         unpaid_pilot=True, secrets=[SECRET])['duplicate'])
        self.assertEqual(self.available(), 1)

    def test_rerendered_raw_receipt_completes_from_the_admitted_receipt(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tests'))
        from test_commerce_order_pilot import fixture, sign, SECRET
        with self.connect() as db:
            db.execute("UPDATE ecommerce SET external_sku='NATIVE-WOO-SYN', external_product_id='1' WHERE nocopk=%s",
                       (self.ecommerce,))
        config = self.pilot_config()
        calls = []
        erp = ReviewedERP('https://erp-test.danks.store', '', {
            'woocommerce|synthetic|10': {'customer': 'SYN-GUEST'}},
            lambda *args: calls.append(args) or {'message': {'sales_order': 'SYNTHETIC-SO'}})
        order = fixture()
        raw = json.dumps(dict(order, meta_data=[{'id': 1, 'key': '_debug_log_source_pending_deletion', 'value': 'x'}])).encode()
        first = self.inbox.receive(raw, sign(raw), site='synthetic', unpaid_pilot=True, secrets=[SECRET])
        self.assertTrue(deliver_one(self.inbox, self.mp, erp, pilot_configs={'synthetic': config}))
        key = ('woocommerce', 'synthetic', '10')
        self.assertEqual(self.inbox.order_status(key)[0]['state'], 'done')
        staged, available = len(calls), self.available()
        rerendered = json.dumps(dict(order, meta_data=[])).encode()  # same revision, internal meta removed
        second = self.inbox.receive(rerendered, sign(rerendered), site='synthetic', unpaid_pilot=True, secrets=[SECRET])
        self.assertFalse(second['duplicate'])  # raw receipts are compared after normalization
        self.assertTrue(deliver_one(self.inbox, self.mp, erp, pilot_configs={'synthetic': config}))
        rows = {row['event_id']: row for row in self.inbox.order_status(key)}
        self.assertEqual(rows[second['event_id']]['state'], 'done')
        self.assertEqual(rows[second['event_id']]['erp']['equivalent_event_id'], first['event_id'])
        self.assertEqual(self.available(), available)
        self.assertFalse([c for c in calls[staged:] if 'stage_order' in str(c) and 'preflight' not in str(c)])

    @unittest.skipUnless(os.environ.get('COMMERCE_WP_CLI'), 'Disposable native Woo CLI not configured')
    def test_native_woo_order_created_updated_and_cancel(self):
        self._native_woo_order_lifecycle()

    def test_native_cash_woo_signed_intake_replay_and_cancel(self):
        self._native_woo_order_lifecycle(cash=True)

    @unittest.skipUnless(os.environ.get('COMMERCE_WP_CLI'), 'Disposable native Woo CLI not configured')
    def test_native_zero_checkout_signed_snapshot_and_cancellation(self):
        from orders import normalize_order

        site = 'shop-test.danks.store'
        secret = 'synthetic-native-woocommerce-webhook-secret'
        app = application(self.inbox, {site: dict(unpaid_pilot=True, secrets=[secret])})
        fixture = str(Path(__file__).with_name('test_native_woo.php').resolve())

        def wp(*args):
            return subprocess.run([os.environ['COMMERCE_WP_CLI'], 'eval-file', fixture, *args],
                                  check=True, capture_output=True, text=True, timeout=60).stdout

        with make_server('127.0.0.1', 8100, app) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                wp('prepare')
                order = json.loads(wp('create', 'zero'))
                key = ('woocommerce', site, str(order['id']))
                deliveries = json.loads(wp('deliver'))
                self.assertTrue(deliveries and all(row['status'] == 202 for row in deliveries), deliveries)
                config = dict(self.pilot_config(order['product']), reviewed_mapping=True)
                source, identity = self.inbox.latest_order_source(key)
                event = normalize_order(source, identity, **config)
                self.assertEqual(event['status'], 'processing')
                self.assertEqual(event['payment_processor'], 'no_payment_required')
                self.assertIsNone(event['processor_payment_id'])
                self.assertEqual(event['commercial']['zero_balance_discount']['coupons'][0]['code'],
                                 'native-zero-fixture')
                time.sleep(1.05)
                wp('cancel', key[2])
                deliveries = json.loads(wp('deliver'))
                self.assertTrue(deliveries and all(row['status'] == 202 for row in deliveries), deliveries)
                source, identity = self.inbox.latest_order_source(key)
                cancelled = normalize_order(source, identity, **config)
                self.assertEqual(cancelled['status'], 'cancelled')
                self.assertEqual(cancelled['commercial_sha256'], event['commercial_sha256'])
            finally:
                server.shutdown()
                worker.join()

    def _native_woo_order_lifecycle(self, cash=False):
        site = 'shop-test.danks.store'
        secret = 'synthetic-native-woocommerce-webhook-secret'
        app = application(self.inbox, {site: dict(unpaid_pilot=True, secrets=[secret])})
        def wp(*args):
            result = subprocess.run([os.environ['COMMERCE_WP_CLI'], *args],
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout
        with self.connect() as db:
            db.execute('UPDATE ecommerce SET site_key=%s WHERE nocopk=%s', (site, self.ecommerce))
        try:
            with make_server('127.0.0.1', 8100, app) as server:
                worker = Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    fixture_path = str(Path(__file__).with_name('test_native_woo.php').resolve())
                    wp('eval-file', fixture_path, 'prepare')
                    fixture_order = json.loads(wp('eval-file', fixture_path, 'create', 'cash' if cash else 'unpaid'))
                    created = json.loads(wp('eval-file', fixture_path, 'deliver'))
                    self.assertIn({'topic': 'order.created', 'status': 202, 'error': None}, created)
                    self.assertTrue(all(entry['status'] == 202 for entry in created), created)
                    order_id = str(fixture_order['id'])
                    key = ('woocommerce', site, order_id)
                    erp_calls, references = [], []
                    native = os.environ.get('COMMERCE_NATIVE_ERP_HTTP') == '1'
                    def request(url, auth, method, body):
                        erp_calls.append(json.loads(body['payload']))
                        if not native:
                            return {'message': {'sales_order': 'SYNTHETIC-WOO-SO'}}
                        from urllib.request import Request, urlopen
                        endpoint = url.replace('https://erp-test.danks.store', 'http://127.0.0.1:8099')
                        req = Request(endpoint, data=json.dumps(body).encode(), method=method,
                                      headers={'Host': 'erp-test.danks.store', 'Content-Type': 'application/json',
                                               'Authorization': 'token synthetic-native-woo-key:synthetic-native-woo-secret'})
                        with urlopen(req, timeout=30) as response:
                            result = json.load(response)
                        references.append(result['message']['sales_order'])
                        if len(erp_calls) == 1:
                            raise TimeoutError('Synthetic lost response after ERP commit')
                        return result
                    policy = dict(company='Native Woo Fixture', currency='USD', selling_price_list='Native Woo USD',
                                  guest_customer='Native Woo Guest', allow_zero_tax_fixture=True) if native else None
                    target = ReviewedERP('https://erp-test.danks.store', '', {
                        '|'.join(key): {'customer': 'SYN-GUEST'}}, request, mapping_policy=policy)
                    config = {site: dict(self.pilot_config(fixture_order['product']), reviewed_mapping=native,
                        cash_receipt_pilot=cash, gateways={'': 'manual_unpaid', 'cod': 'cash'})}
                    with self.connect() as db:
                        db.execute("UPDATE ecommerce SET external_sku='NATIVE-WOO-SYN', external_product_id=%s WHERE nocopk=%s",
                                   (str(fixture_order['product']), self.ecommerce))
                    while deliver_one(self.inbox, self.mp, target, site=site, pilot_configs=config):
                        pass
                    if native:
                        pending, = self.inbox.order_status(key)
                        self.assertEqual((pending['state'], pending['mushroomprocess']['status']),
                                         ('pending', 'applied'), pending)
                        self.assertIsNone(pending['erp'])
                        self.assertEqual(len(references), 1, erp_calls)
                        with self.connect() as db:
                            db.execute("UPDATE commerce_delivery SET next_attempt_at=now()")
                        self.assertTrue(deliver_one(self.inbox, self.mp, target, site=site, pilot_configs=config))
                        self.assertEqual(len(set(references)), 1)
                    accepted = self.inbox.order_status(key)
                    self.assertEqual(len(accepted), 1, accepted)
                    self.assertTrue(all(receipt['state'] == 'done' for receipt in accepted), accepted)
                    self.assertEqual(erp_calls[0]['event']['status'], 'pending')
                    with self.connect() as db:
                        event_id = accepted[0]['event_id']
                        raw = bytes(db.execute('SELECT raw_body FROM commerce_inbox WHERE event_id=%s',
                                               (event_id,)).fetchone()[0])
                        self.assertEqual(db.execute('SELECT sum(quantity) FROM mp_commerce_reservations').fetchone()[0], 1)
                    signature = base64.b64encode(hmac.digest(secret.encode(), raw, 'sha256')).decode()
                    from urllib.request import Request, urlopen
                    from urllib.error import HTTPError
                    url = 'http://127.0.0.1:8100/webhooks/woocommerce/' + site
                    for signed, expected in ((signature, 202), ('invalid', 400)):
                        req = Request(url, data=raw, headers={'Content-Type': 'application/json',
                                                              'X-WC-Webhook-Signature': signed})
                        try:
                            with urlopen(req) as resp:
                                self.assertEqual(resp.status, expected)
                                self.assertEqual(json.load(resp), {'event_id': event_id, 'duplicate': True})
                        except HTTPError as exc:
                            self.assertEqual(exc.code, expected)
                    self.assertEqual(self.inbox.order_status(key), accepted)
                    time.sleep(1.05)  # Separate source revisions for the cancellation acceptance.
                    wp('eval-file', fixture_path, 'cancel', order_id)
                    updated = json.loads(wp('eval-file', fixture_path, 'deliver'))
                    self.assertIn({'topic': 'order.updated', 'status': 202, 'error': None}, updated)
                    self.assertTrue(all(entry['status'] == 202 for entry in updated), updated)
                    while deliver_one(self.inbox, self.mp, target, site=site, pilot_configs=config):
                        pass
                    receipts = self.inbox.order_status(key)
                    self.assertEqual(len(receipts), 2, receipts)
                    self.assertTrue(all(receipt['state'] == 'done' for receipt in receipts), receipts)
                    self.assertEqual(erp_calls[-1]['event']['status'], 'cancelled')
                    with self.connect() as db:
                        self.assertEqual(db.execute('SELECT count(*) FROM mp_commerce_reservations').fetchone()[0], 0)
                        self.assertEqual(db.execute('SELECT count(*) FROM mp_commerce_orders').fetchone()[0], 1)
                        self.assertEqual(db.execute('SELECT sales_order FROM mp_commerce_erp_links').fetchone()[0],
                                         references[0] if native else 'SYNTHETIC-WOO-SO')
                        self.assertEqual(db.execute('SELECT count(*) FROM mp_commerce_events').fetchone()[0], 2)
                    print('Native Woo fixture:', order_id, 'receipts:', [row['event_id'] for row in receipts],
                          'ERP:', receipts[-1]['erp']['sales_order'])
                finally:
                    server.shutdown()
                    worker.join()
        finally:
            with self.connect() as db:
                db.execute("UPDATE ecommerce SET site_key='synthetic' WHERE nocopk=%s", (self.ecommerce,))

    def available(self):
        with self.connect() as db:
            # The existing channel snapshot joins gross stock to reservation-adjusted
            # stock. Never replace its raw inventory function or subtract twice.
            return db.execute("SELECT r.available_quantity FROM mp_ecommerce_catalog_inventory() c JOIN mp_commerce_inventory() r USING(ecommerce_id) WHERE c.ecommerce_id=%s",(self.ecommerce,)).fetchone()[0]

    def test_paid_at_creation_and_pending_both_reserve_then_cancel_releases(self):
        for initial in ('processing','pending'):
            with self.subTest(initial=initial):
                self.setUp()
                self.assertEqual(self.available(),2)
                first=self.receive(status=initial)
                self.assertTrue(deliver_one(self.inbox,self.mp,lambda event,mp:{'sales_order':'SYNTHETIC-SO'}))
                self.assertEqual(self.available(),1)
                self.assertTrue(self.receive(status=initial)['duplicate'])
                self.assertFalse(deliver_one(self.inbox,self.mp,lambda *_:self.fail('Duplicate delivered')))
                self.receive(status='cancelled',date_modified_gmt='2026-10-30T10:00:02')
                deliver_one(self.inbox,self.mp,lambda event,mp:{'sales_order':'SYNTHETIC-SO'})
                self.assertEqual(self.available(),2)
                with self.connect() as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM mp_commerce_orders').fetchone()[0],1)
                    self.assertEqual(db.execute('SELECT count(*) FROM mp_commerce_events').fetchone()[0],2)
                    self.assertEqual(db.execute('SELECT storage_location_id FROM products WHERE item_id=%s LIMIT 1',(self.item,)).fetchone()[0],self.storage)

    def test_partial_shipment_then_cancel_preserves_physical_history(self):
        lines=[{'id':1,'product_id':1,'variation_id':0,'sku':'SYN-1','quantity':2}]
        self.receive(line_items=lines)
        # ERP references and payment evidence below are explicit contract mocks,
        # not proof of submitted ERP documents or Clover sandbox transactions.
        deliver_one(self.inbox,self.mp,lambda event,mp:{'sales_order':'SYNTHETIC-SO','sales_invoice':'SYNTHETIC-SI','payment_entry':'SYNTHETIC-PE'})
        self.assertEqual(self.available(),0)
        evidence={'provider':'woocommerce','site_key':'synthetic','external_order_id':'10','processor':'clover','verification':'verified_adapter','state':'captured','payment_id':'fixture-capture','currency':'USD','captured_amount':'12.00','refunded_amount':'0'}
        with self.connect() as db:
            db.execute('SELECT mp_commerce_match_payment(%s::jsonb)',(json.dumps(evidence),))
            db.execute("SELECT mp_commerce_confirm_reservation('woocommerce','synthetic','10')")
            product=db.execute('SELECT nocopk FROM products WHERE item_id=%s ORDER BY nocopk LIMIT 1',(self.item,)).fetchone()[0]
            shipped=db.execute("INSERT INTO locations(name,active,type) VALUES('Shipped',true,'Terminal') RETURNING nocopk").fetchone()[0]
        ack=json.dumps([{'line_id':'1','product_ids':[product]}])
        with self.assertRaisesRegex(Exception,'physically shipped'):
            with self.connect() as db:db.execute("SELECT mp_commerce_acknowledge_products('woocommerce','synthetic','10','fixture-movement',%s::jsonb)",(ack,))
        with self.connect() as db:
            # Explicit operator movement in this empty synthetic database, outside
            # webhook ingestion; storefront events never perform this update.
            db.execute('UPDATE products SET storage_location_id=%s WHERE nocopk=%s',(shipped,product))
            for expected in ('partial','duplicate'):
                self.assertEqual(db.execute("SELECT mp_commerce_acknowledge_products('woocommerce','synthetic','10','fixture-movement',%s::jsonb)",(ack,)).fetchone()[0],expected)
        self.receive(line_items=lines,date_modified_gmt='2026-10-30T10:00:01')
        deliver_one(self.inbox,self.mp,lambda event,mp:{'sales_order':'SYNTHETIC-SO','sales_invoice':'SYNTHETIC-SI','payment_entry':'SYNTHETIC-PE'})
        self.assertEqual(self.available(),0)
        self.receive(status='cancelled',line_items=lines,date_modified_gmt='2026-10-30T10:00:02')
        deliver_one(self.inbox,self.mp,lambda event,mp:{'sales_order':'SYNTHETIC-SO','sales_invoice':'SYNTHETIC-SI','payment_entry':'SYNTHETIC-PE'})
        self.assertEqual(self.available(),1)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM mp_commerce_shipped_products').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT storage_location_id FROM products WHERE nocopk=%s',(product,)).fetchone()[0],shipped)
            self.assertEqual(db.execute('SELECT count(*) FROM mp_commerce_reservations').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM mp_commerce_orders').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM mp_commerce_erp_links').fetchone()[0],1)

        from shipment_reconciliation import reconcile_shipment
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        target = SimpleNamespace(base='https://erp-test.danks.store', authorization='fixture', request=Mock())
        target.request.return_value = {'message': {'status': 'partial'}}
        with patch('shipment_reconciliation.staging_pair'):
            self.assertEqual(reconcile_shipment(self.mp, target, ('woocommerce', 'synthetic', '10'),
                             'fixture-movement', 'fixture-key-' * 3), {'status': 'partial'})
        packet = json.loads(target.request.call_args.args[-1]['payload'])
        self.assertEqual(packet['sales_order'], 'SYNTHETIC-SO')
        self.assertEqual(packet['lines'], [{'line_id': '1', 'item_code': 'ERP-SYN-1', 'quantity': 1}])

    def test_operator_decision_concurrency_staleness_and_requeue(self):
        from inbox import DecisionConflictError, StaleOrderRevisionError

        first = self.receive(status='processing')
        key = ('woocommerce', 'synthetic', '10')
        with self.connect() as db:
            db.execute("UPDATE commerce_delivery SET state='dead', attempts=1, last_error='owner_distribution_decision_required' WHERE event_id=%s",
                       (first['event_id'],))
        status_row = self.inbox.order_status(key)[0]
        args = dict(
            revision=status_row['revision'],
            event_id=first['event_id'],
            commercial_sha256='a' * 64,
            blocker_code='owner_gift_confirmation_required',
            decision='approve_owner_gift',
            treatment='owner_distribution',
            policy_id='owner-gift-2026',
            policy_version=1,
            policy_reference='REV-OWNER-GIFT-2026',
            actor='owner@danks.store',
            actor_roles=['owner'],
            reason='Confirmed personal gift',
            supporting_reference='MEMO-10',
            status='approved',
        )
        # Concurrent duplicate submissions produce exactly 1 accepted and 3 idempotent duplicates
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: self.inbox.record_operator_decision(key, **args), range(4)))
        self.assertEqual(sorted(r[0] for r in results), ['accepted', 'duplicate', 'duplicate', 'duplicate'])
        self.assertEqual(len({r[1]['decision_id'] for r in results}), 1)
        # Delivery atomically requeued to pending
        after = self.inbox.order_status(key)[0]
        self.assertEqual(after['state'], 'pending')
        self.assertIsNone(after['last_error'])
        # Conflicting decision on the same receipt fails closed
        with self.assertRaises(DecisionConflictError):
            self.inbox.record_operator_decision(key, **dict(args, decision='escalate_administrator', treatment=None, status='escalated'))
        # Newer revision supersedes pending decision and rejects stale submission
        second = self.receive(status='processing', date_modified_gmt='2026-10-30T10:05:00')
        self.assertIsNone(self.inbox.approved_decision(key, status_row['revision'], first['event_id']))
        self.assertEqual(self.inbox.order_decisions(key)[0]['status'], 'superseded')
        with self.assertRaises(StaleOrderRevisionError):
            self.inbox.record_operator_decision(key, **args)
        # Outcome update persists cleanly
        new_rev = self.inbox.order_status(key)[-1]['revision']
        _, saved = self.inbox.record_operator_decision(key, **dict(args, revision=new_rev, event_id=second['event_id']))
        self.inbox.note_decision_outcome(saved['decision_id'], outcome='completed', detail={'sales_order': 'SO-1', 'sales_invoice': 'SI-1'})
        self.assertEqual(self.inbox.order_decisions(key)[0]['outcome'], 'completed')

if __name__=='__main__':unittest.main()
