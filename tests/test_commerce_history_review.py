import json
from pathlib import Path
import sqlite3
import sys
import unittest
import test_commerce_history_cutover as fixture

ROOT = Path(__file__).parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'integrations/commerce')]
from commerce_history_review import apply, digest, prepare
from orders import woo_source, OrderReview


class Store:
    isolated = True

    def __init__(self):
        self.db = sqlite3.connect(':memory:')
        self.db.execute('create table history(id text primary key, payload text)')

    def read(self, key):
        row = self.db.execute('select payload from history where id=?', (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def insert(self, key, row):
        with self.db:
            self.db.execute('insert into history values (?,?)', (key, json.dumps(row)))
        raise TimeoutError


class HistoricalReview(unittest.TestCase):
    def setUp(self):
        f = fixture.HistoryCutoverTests()
        f.setUp()
        self.raw = f.source['orders'][0]
        self.raw.update(currency='USD', orderNumber='display')
        self.event = dict(kind='payment', tender='clover', reference='synthetic',
                          date='2026-01-01', amount='31.81')
        self.row = dict(woo_id=5, customer='Existing Buyer', accounting_matches=[], reviewed=True,
                        mp_disposition='history_only', events=[self.event],
                        lines={'line': dict(item='current-sku', woo=34, uom='Nos', variation=None)})
        self.policy = dict(company='Fixture', receivable='AR', income='Sales', tax='Tax',
                           shipping='Shipping', woo_site='fixture', erp_site='fixture', currency='USD',
                           cash='Cash', clover='Clearing', open_dates=['2026-01-01'])
        f.woo['history_keys'] = []
        f.erp['history_keys'] = []
        self.inputs = [f.source, f.woo, f.erp, dict(policy=self.policy, prior_receipts=[], orders={'fixture': self.row})]

    def preview(self):
        self.inputs[-1]['archive_sha256'] = digest(self.inputs[0])
        return prepare(*self.inputs)

    def test_interrupted_after_each_commit_and_retry(self):
        targets = dict(woo=Store(), erp=Store())
        approved = digest(self.preview())
        for _ in targets:
            with self.assertRaises(TimeoutError):
                apply(self.inputs, approved, targets)
        first = apply(self.inputs, approved, targets)
        self.assertEqual(first, apply(self.inputs, approved, targets))
        for target in targets.values():
            self.assertEqual(target.db.execute('select count(*) from history').fetchone()[0], 1)
        self.policy['cash'] = 'Changed'
        with self.assertRaisesRegex(ValueError, 'Stale'):
            apply(self.inputs, approved, targets)

    def test_accounting(self):
        sale, payment = self.preview()['orders'][0]['drafts']
        self.assertEqual((sale['update_stock'], payment['paid_to']), (0, 'Clearing'))
        self.event['tender'] = 'cash'
        self.raw['fulfillmentStatus'] = 'PARTIALLY_SHIPPED'
        sale, payment = self.preview()['orders'][0]['drafts']
        self.assertEqual((sale['doctype'], payment['paid_to']), ('Sales Order', 'Cash'))
        self.row['events'] = []
        self.raw['paymentStatus'] = 'AWAITING_PAYMENT'
        self.assertEqual(len(self.preview()['orders'][0]['drafts']), 1)
        self.raw.update(paymentStatus='CANCELLED', fulfillmentStatus='WILL_NOT_DELIVER')
        self.assertFalse(self.preview()['orders'][0]['drafts'])

    def test_refunds(self):
        for status, amount in [('REFUNDED', '31.81'), ('PARTIALLY_REFUNDED', '1.23')]:
            self.raw.update(paymentStatus=status, refundedAmount=amount)
            self.row['events'] = [self.event, dict(self.event, reference='return', amount=amount, kind='refund')]
            drafts = self.preview()['orders'][0]['drafts']
            self.assertEqual((drafts[2]['doctype'], drafts[3]['paid_amount']), ('Credit review', amount))

    def test_variations_and_charges(self):
        line = self.raw['items'][0]
        line.update(quantity=1, combinationId=3)
        self.raw['items'].append(dict(line, id='other'))
        self.row['lines']['line']['variation'] = 3
        self.row['lines']['other'] = self.row['lines']['line']
        self.raw.update(discount=2, shippingOption=dict(shippingRate=2))
        self.assertEqual(len(self.preview()['orders'][0]['drafts'][0]['items']), 2)

    def test_blockers(self):
        for key, value in [('accounting_matches', ['GL']), ('woo_id', 8), ('events', [])]:
            old = self.row[key]
            self.row[key] = value
            with self.assertRaises(ValueError):
                self.preview()
            self.row[key] = old
        self.raw['id'] = None
        with self.assertRaises(ValueError):
            self.preview()

    def test_live_exclusion(self):
        for row in [dict(payment_method='ecwid_history'), dict(created_via='rootedops-ecwid-history'),
                    dict(meta_data=[dict(key='_rootedops_ecwid_history_key')])]:
            with self.assertRaisesRegex(OrderReview, 'historical_order_excluded'):
                woo_source(json.dumps(row), 'fixture', 'event')

    def test_previous_receipts_stop_new_drafts(self):
        from commerce_history_inventory import reconcile
        packet = self.preview()
        packet['source_sha'] = digest(self.inputs[0])
        woo = [dict(source_id='fixture', woo_id=3, result='created')]
        rows = reconcile(self.inputs[0], packet, woo, [])
        self.assertIsNone(rows[0]['sales_order'])
        self.inputs[-1]['prior_receipts'].append(rows[0]['source_key'])
        with self.assertRaisesRegex(ValueError, 'Prior history'):
            self.preview()
        with self.assertRaises(ValueError):
            reconcile(self.inputs[0], packet, woo * 2, [])

    def test_verified_open_sale_reuses_prior_draft(self):
        self.raw.update(paymentStatus='AWAITING_PAYMENT', fulfillmentStatus='PROCESSING')
        self.row['events'] = []
        p = self.preview()['orders'][0]
        self.row['prior'] = dict(verified=True, source_hash=digest(self.raw), woo_id=9, sales_order='SO',
                                 payload_hash='a' * 64, draft_hash='b' * 64)
        self.inputs[-1]['prior_receipts'] = [p['source_key']]
        self.inputs[1].update(history_keys=[p['source_key']], readback={p['source_key']: 9})
        self.inputs[2].update(history_keys=[p['erp_key']], readback={p['erp_key']: 'SO'})
        self.assertEqual(self.preview()['orders'][0]['drafts'], [])
        self.inputs[2]['readback'][p['erp_key']] = 'other'
        with self.assertRaisesRegex(ValueError, 'mismatch'):
            self.preview()

    def test_delivery_alone_does_not_create_debt(self):
        self.raw['paymentStatus'] = 'AWAITING_PAYMENT'
        self.row['events'] = []
        with self.assertRaisesRegex(ValueError, 'independent'):
            self.preview()
        self.row.update(balance_decision='confirmed_outstanding', balance_evidence='reviewed-ledger')
        self.assertEqual(self.preview()['orders'][0]['drafts'][0]['doctype'], 'Sales Invoice')
