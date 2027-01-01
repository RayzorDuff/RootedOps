"""Synthetic reconciliation, scoped migration and repeat execution. No live system or real data."""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import commerce_ecwid_capture as capture  # noqa: E402
import commerce_ecwid_retirement_audit as audit  # noqa: E402
import commerce_history_reconcile as reconcile  # noqa: E402


def order(oid, payment='PAID', fulfillment='DELIVERED', **extra):
    return dict(id=oid, orderNumber=oid, email='', createDate='2026-03-01 12:00:00 +0000',
                paymentStatus=payment, fulfillmentStatus=fulfillment, total=10, subtotal=10, tax=0,
                usdTotal=10, externalTransactionId='txn-' + oid,
                items=[dict(id='line', productId=1, sku='sku', name='Synthetic', quantity=1, price=10)], **extra)


class Destinations:
    """In-memory Woo, ERP and MP. Idempotent by source identity, like the real adapters."""

    def __init__(self, source):
        self.source = source
        self.woo = dict(users=[], products=[], history=[], ecwid_content_references=0)
        self.erp = dict(email_customers={}, woo_customers={}, customer_woo={}, items={'sku': True}, identities={},
                        sales_orders=[], unidentified_orders=[], invoices=[], payments=[], vouchers=[],
                        side_effects=dict(stock_ledger_entries=0, queued_emails=0))
        self.mp = []
        self.sent = []
        self.lose_woo_reply = False

    def snapshot(self, source, output, dispositions=None):
        woo, erp, mp = copy.deepcopy((self.woo, self.erp, self.mp))
        for name, value in (('woo', woo), ('erp', erp), ('mp', mp)):
            reconcile.write(output / (name + '.json'), value)
        return woo, erp, mp

    def add_history(self, name, plan):
        if name == 'woo':
            if not any(r['source_key'] == plan['source_key'] for r in self.woo['history']):
                self.woo['history'].append(dict(
                    woo_id=len(self.woo['history']) + 1, source_key=plan['source_key'], total=plan['total'],
                    currency='USD', status=plan['status'], payment=plan['source_payment'],
                    fulfillment=plan['source_fulfillment']))
        elif plan['erp_key'] not in self.erp['identities']:
            doc = 'SO-' + plan['id']
            self.erp['identities'][plan['erp_key']] = dict(doctype='Sales Order', name=doc)
            self.erp['sales_orders'].append(dict(name=doc, docstatus=0, grand_total=plan['total'],
                                                 source_key=plan['source_key']))

    def remote(self, kind, value, receipts):
        self.sent.append((kind, [p['id'] for p in value['orders']], value.get('dry_run', False)))
        if not value.get('dry_run'):
            for plan in value['orders']:
                self.add_history(kind, plan)
        if kind == 'woo' and self.lose_woo_reply:
            self.lose_woo_reply = False
            raise RuntimeError('woo operation failed')
        return [dict(source_id=p['id']) for p in value['orders']]

    def drafts(self, script, value, receipts):
        results = []
        for action in value['actions']:
            name = action['step'] + '-' + action['id']
            rows = self.erp['payments'] if 'payment' in action['step'] else self.erp['invoices']
            exists = any(r['name'] == name for r in rows)
            if not exists and not value['dry_run']:
                if 'payment' in action['step']:
                    rows.append(dict(name=name, docstatus=0, source_key=action['source_key'],
                                     payment_type='Pay' if action['step'] == 'refund_payment' else 'Receive'))
                else:
                    rows.append(dict(name=name, docstatus=0, source_key=action['source_key'],
                                     is_return=action['step'] == 'credit', grand_total=action['total']))
            results.append(dict(id=action['id'], step=action['step'], name=name,
                                result='reused' if exists else 'created'))
        return results

    def submit(self):
        for row in self.erp['invoices'] + self.erp['payments']:
            row['docstatus'] = 1


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name) / 'work'
        self.source = dict(store_id='95802503', profile=dict(formatsAndUnits=dict(currency='USD')),
                           orders=[order('A'), order('B', 'REFUNDED', 'RETURNED', refundedAmount=10),
                                   order('C', 'AWAITING_PAYMENT', 'AWAITING_PROCESSING')])
        self.world = Destinations(self.source)
        for target, replacement in (('snapshot', self.world.snapshot), ('remote', self.world.remote),
                                    ('erp_python', self.world.drafts)):
            patcher = patch.object(reconcile, target, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_tool(self, *args, dispositions=None, code=0):
        source = Path(self.temp.name) / 'source.json'
        reconcile.write(source, self.source)
        argv = [args[0], '--source', str(source), '--work', str(self.work), *args[1:]]
        if dispositions:
            path = Path(self.temp.name) / 'dispositions.json'
            reconcile.write(path, dispositions)
            argv += ['--dispositions', str(path)]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(reconcile.main(argv), code)
        return json.loads(output.getvalue())

    def decisions(self, **overrides):
        template = json.loads((self.work / 'dispositions.template.json').read_text())
        for oid, blocks in overrides.items():
            template['orders'][oid].update(blocks)
        template['accounting_signoff_reference'] = 'SIGNOFF'
        template['policy'].update(cash_account='Cash', clover_account='Clearing')
        return template

    def codes(self, oid):
        result = json.loads((self.work / 'report.json').read_text())
        return {r['code'] for r in result['exceptions'] if r['order_id'] == oid}


class MigrationTests(Base):
    def test_only_missing_records_are_sent_and_repeats_are_noops(self):
        self.world.add_history('erp', reconcile.compile_one(
            self.source, self.source['orders'][0], self.world.woo, self.world.erp))
        preview = self.run_tool('missing')
        self.assertEqual(preview['preview'], dict(erp=1, woo=2))
        self.assertEqual(self.world.sent, [])
        # The Woo reply is lost after it committed; the retry has nothing left to create.
        self.world.lose_woo_reply = True
        with self.assertRaises(RuntimeError):
            self.run_tool('missing', '--approved', preview['review_sha'])
        self.assertEqual(self.world.sent, [('erp', ['B'], False), ('woo', ['A', 'B'], False)])
        self.world.sent.clear()
        self.assertEqual(self.run_tool('missing', '--approved', preview['review_sha']), dict(result='nothing_to_do'))
        self.assertEqual(self.world.sent, [])
        self.assertEqual(len(self.world.woo['history']), 2)
        self.assertEqual(len(self.world.erp['sales_orders']), 2)

    def test_rehearsal_writes_nothing_and_changed_source_needs_a_new_preview(self):
        sha = self.run_tool('missing')['review_sha']
        self.run_tool('missing', '--approved', sha, '--rehearse')
        self.assertEqual(self.world.woo['history'], [])
        self.assertEqual(self.world.sent, [('erp', ['A', 'B'], True)])
        self.source['orders'][0]['fulfillmentStatus'] = 'SHIPPED'
        with self.assertRaisesRegex(ValueError, 'preview again'):
            self.run_tool('missing', '--approved', sha)

    def test_open_unpaid_checkout_is_listed_not_imported_until_decided(self):
        self.run_tool('snapshot')
        self.assertIn('open_order_needs_disposition', self.codes('C'))
        self.assertNotIn('missing_woo_history', self.codes('C'))
        decided = self.decisions(C=dict(history='import'))
        self.assertEqual(self.run_tool('missing', dispositions=decided)['preview'], dict(erp=3, woo=3))

    def test_unclaimed_historical_draft_stops_the_import(self):
        self.world.erp['unidentified_orders'] = ['SO-ORPHAN']
        with self.assertRaisesRegex(ValueError, 'unclaimed'):
            self.run_tool('missing')
        self.assertEqual(self.world.sent, [])

    def test_duplicates_block_migration_for_that_order_only(self):
        plan = reconcile.compile_one(self.source, self.source['orders'][0], self.world.woo, self.world.erp)
        self.world.add_history('woo', plan)
        self.world.woo['history'] *= 2
        self.assertEqual(self.run_tool('missing')['preview'], dict(erp=1, woo=1))
        self.assertIn('duplicate_woo_history', self.codes('A'))
        self.run_tool('verify', code=1)


class AccountingTests(Base):
    def migrate(self):
        self.run_tool('missing', '--approved', self.run_tool('missing')['review_sha'])
        self.run_tool('snapshot')

    def decided(self):
        post = dict(decision='post', reference='ACCT-1')
        return self.decisions(
            A=dict(accounting=post, payment=dict(tender='clover', date='2026-03-01', reference='txn-A')),
            B=dict(accounting=post, payment=dict(tender='cash', date='2026-03-01', reference='txn-B'),
                   refund=dict(date='2026-03-02', reference='refund-B')))

    def step(self, decisions):
        preview = self.run_tool('accounting', dispositions=decisions)
        if not preview['preview']['actions']:
            return []
        first = self.run_tool('accounting', '--approved', preview['review_sha'], dispositions=decisions)
        # Running the same approval again finds nothing further to create.
        self.assertEqual(self.run_tool('accounting', '--approved', preview['review_sha'], dispositions=decisions),
                         dict(result='nothing_to_do'))
        return sorted((row['id'], row['step']) for row in first['drafts'])

    def test_drafts_advance_one_step_after_each_submission_without_duplicates(self):
        self.migrate()
        decisions = self.decided()
        self.run_tool('verify', dispositions=decisions, code=1)  # C is open and unknown to MushroomProcess
        decisions['orders']['C']['open'] = dict(decision='abandoned_checkout', reference='R-C')
        self.assertEqual(self.step(decisions), [('A', 'invoice'), ('B', 'invoice')])
        self.assertEqual(self.step(decisions), [])
        self.world.submit()
        self.assertEqual(self.step(decisions), [('A', 'payment'), ('B', 'payment')])
        self.world.submit()
        self.assertEqual(self.step(decisions), [('B', 'credit')])
        self.world.submit()
        self.assertEqual(self.step(decisions), [('B', 'refund_payment')])
        self.world.submit()
        self.assertEqual(self.step(decisions), [])
        self.assertEqual((len(self.world.erp['invoices']), len(self.world.erp['payments'])), (3, 3))
        self.run_tool('verify', dispositions=decisions)
        evidence = json.loads((self.work / 'history-reconcile.json').read_text())
        self.assertEqual(evidence['unresolved_items'], ['C'])

    def test_prior_voucher_stops_posting_and_already_booked_closes_it(self):
        self.migrate()
        self.world.erp['vouchers'] = [dict(doctype='Journal Entry', name='JV-1', reference='txn-A')]
        decisions = self.decided()
        self.assertEqual(self.step(decisions), [('B', 'invoice')])
        self.assertIn('possible_prior_posting', self.codes('A'))
        decisions['orders']['A']['accounting'] = dict(decision='already_booked', reference='JV-1')
        self.run_tool('snapshot', dispositions=decisions)
        self.assertEqual(self.codes('A'), set())

    def test_missing_refund_amount_and_partial_refunds_stay_with_the_accountant(self):
        self.source['orders'][1]['refundedAmount'] = 0
        self.migrate()
        self.run_tool('snapshot')
        self.assertIn('refund_amount_missing', self.codes('B'))
        self.assertEqual(self.step(self.decided()), [('A', 'invoice')])

    def test_side_effects_and_ecwid_content_are_reported(self):
        self.world.erp['side_effects']['stock_ledger_entries'] = 1
        self.world.woo['ecwid_content_references'] = 2
        self.run_tool('verify', code=1)
        self.assertEqual(self.codes('*'), {'history_has_stock_ledger_entries',
                                           'published_content_still_references_ecwid'})

    def test_report_and_files_are_private_and_free_of_customer_details(self):
        self.source['orders'][0].update(email='private@example.invalid', shippingPerson=dict(name='Private Person'))
        self.world.erp['email_customers'] = {'private@example.invalid': ['Private Person']}
        self.run_tool('snapshot')
        for name in ('report.json', 'exceptions.csv', 'history-reconcile.json', 'dispositions.template.json'):
            path = self.work / name
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertNotIn('Private Person', path.read_text())
            self.assertNotIn('private@example.invalid', path.read_text())


class StatusCorrectionTests(unittest.TestCase):
    def test_target_follows_the_source_and_recorded_decisions(self):
        import commerce_history_reconcile as history
        source = {'store_id': history.STORE, 'orders': [
            dict(id='1', paymentStatus='PAID', fulfillmentStatus='DELIVERED'),
            dict(id='2', paymentStatus='PAID', fulfillmentStatus='AWAITING_PROCESSING'),
            dict(id='3', paymentStatus='PAID', fulfillmentStatus='DELIVERED')]}
        woo = {'history': [dict(woo_id=10 + i, status=status, payment='PAID', fulfillment=fulfillment)
                           for i, status, fulfillment in ((1, 'processing', 'AWAITING_PROCESSING'),
                                                          (2, 'processing', 'AWAITING_PROCESSING'),
                                                          (3, 'completed', 'DELIVERED'))]}
        result = {'exceptions': [], 'orders': [
            dict(id=row['id'], woo_id=10 + int(row['id']), payment=row['paymentStatus'],
                 fulfillment=row['fulfillmentStatus'], total='1.00', order_sha='a' * 64) for row in source['orders']]}
        rows = history.status_corrections(source, woo, result)
        self.assertEqual([(r['order_id'], r['from'], r['to']) for r in rows], [('1', 'processing', 'completed')])
        decided = {'orders': {'2': {'open': {'decision': 'fulfilled_outside_ecwid', 'reference': 'seen'}}}}
        rows = history.status_corrections(source, woo, result, decided)
        self.assertEqual([(r['order_id'], r['to']) for r in rows], [('1', 'completed'), ('2', 'completed')])
        # A record already corrected to completed is never reopened from the older Ecwid status.
        woo['history'][1]['status'] = 'completed'
        self.assertEqual([r['order_id'] for r in history.status_corrections(source, woo, result)], ['1'])
        result['exceptions'] = [dict(order_id='1', code='woo_total_differs')]
        self.assertEqual(history.status_corrections(source, woo, result), [])


class EvidenceTests(Base):
    CARD = dict(tender='Debit Card', report_datetime='2026-03-01T10:00', amount='10.00')

    def row(self, oid, disposition, payment='AWAITING_PAYMENT', fulfillment='DELIVERED', receipts=(), **extra):
        return dict(ecwid_id=oid, source_total='10.00', source_payment_status=payment,
                    source_fulfillment_status=fulfillment, disposition=disposition,
                    clover_report_candidates=list(receipts), **extra)

    def evidence(self, rows, *args):
        path = Path(self.temp.name) / 'worksheet.json'
        reconcile.write(path, dict(orders=rows, sources=[]))
        return self.run_tool('evidence', '--worksheet', str(path), '--reference', 'OWNER-1', *args)

    def test_receipts_are_never_upgraded_or_shared_and_bookkeeping_is_deferred(self):
        other = dict(self.CARD, report_datetime='2026-03-02T10:00')
        export = {'Payment Date': '01-Mar-2026 10:00 AM MST', 'Payment ID': 'PAY-R', 'Tender': 'Debit Card',
                  'Amount': '10.00', 'Refund Amount': '10.00'}
        self.source['orders'] = [order('A', 'AWAITING_PAYMENT'), order('B', 'AWAITING_PAYMENT'),
                                 order('C', 'AWAITING_PAYMENT'), order('D', 'PAID', 'AWAITING_PROCESSING'),
                                 order('E', 'REFUNDED', 'WILL_NOT_DELIVER', refundedAmount=10)]
        for plan in (reconcile.compile_one(self.source, raw, self.world.woo, self.world.erp)
                     for raw in self.source['orders']):
            self.world.add_history('woo', plan)
            self.world.add_history('erp', plan)
        self.world.mp = [dict(ecwid_order_id=oid, processor_payment_id='MP-' + oid, processor_payment_amount=10,
                              order_total=10, clover_payment_id=None) for oid in ('A', 'B')]
        rows = [self.row('A', 'strong_card_candidate', receipts=[other]),
                # Listed as strong, but the same receipt also appears under another order.
                self.row('B', 'strong_card_candidate', receipts=[self.CARD]),
                self.row('C', 'ambiguous_card_candidate', receipts=[self.CARD]),
                self.row('D', 'defer_unverified_payment', 'PAID', 'AWAITING_PROCESSING'),
                self.row('E', 'full_refund_evidence', 'REFUNDED', 'WILL_NOT_DELIVER', clover_csv_candidate=export)]
        self.run_tool('snapshot')
        summary = self.evidence(rows)
        self.assertEqual(summary['classifications'], dict(strong_card_match=1, ambiguous_card=2, unverified=1,
                                                          refunded=1))
        self.assertEqual((summary['processor_identities'], summary['needs_open_decision']), (2, ['D']))
        entries = json.loads((self.work / 'dispositions.evidence.json').read_text())['orders']
        self.assertEqual(entries['A']['payment'], dict(tender='clover', date='2026-03-02', reference='MP-A'))
        self.assertNotIn('payment', entries['B'])
        self.assertEqual({e['accounting']['decision'] for e in entries.values()}, {'deferred'})
        self.assertEqual(os.stat(self.work / 'payment-evidence.json').st_mode & 0o777, 0o600)

        self.evidence(rows, '--delivered', 'D')
        decided = json.loads((self.work / 'dispositions.evidence.json').read_text())
        summary = self.run_tool('report', dispositions=decided)
        self.assertEqual((summary['orders_with_exceptions'], summary['orders_deferred']), (0, 5))
        gate = audit.verify_history_reconciliation_report(self.work / 'history-reconcile.json')
        self.assertEqual((gate['ok'], gate['deferred_accounting_count']), (True, 5))
        # Nothing is offered for posting while the bookkeeping is deferred.
        self.assertEqual(self.run_tool('accounting', dispositions=decided)['preview'], dict(actions=0))

        # A voucher posted twice is an error today and is not covered by the deferral.
        self.world.erp['payments'] = [dict(name='PE-1', docstatus=1, source_key=reconcile.source_key(
            reconcile.STORE, 'A'), payment_type='Receive')]
        self.world.erp['vouchers'] = [dict(name='PE-2', reference='MP-A')]
        self.run_tool('verify', dispositions=decided, code=1)

    def test_earlier_decisions_are_kept_and_changed_records_are_rejected(self):
        rows = [self.row('A', 'defer_unverified_payment', 'PAID', 'DELIVERED'),
                self.row('B', 'defer_unverified_payment', 'REFUNDED', 'RETURNED'),
                self.row('C', 'defer_unverified_payment', 'AWAITING_PAYMENT', 'AWAITING_PROCESSING')]
        self.run_tool('snapshot')
        earlier = self.decisions(C=dict(open=dict(decision='abandoned_checkout', reference='EARLIER'),
                                        accounting=dict(decision='none', reference='EARLIER')))
        path = Path(self.temp.name) / 'worksheet.json'
        reconcile.write(path, dict(orders=rows, sources=[]))
        self.run_tool('evidence', '--worksheet', str(path), '--reference', 'OWNER-1', dispositions=earlier)
        entry = json.loads((self.work / 'dispositions.evidence.json').read_text())['orders']['C']
        self.assertEqual((entry['open']['reference'], entry['accounting']['decision']), ('EARLIER', 'none'))
        rows[0]['source_total'] = '11.00'
        with self.assertRaisesRegex(ValueError, 'differs from the worksheet'):
            self.evidence(rows)
        with self.assertRaisesRegex(ValueError, 'lacks captured orders: C'):
            self.evidence(rows[:2])


class CaptureTests(unittest.TestCase):
    def test_refused_customer_endpoint_is_recorded_and_evidence_is_sealed(self):
        import ecwid_migrate
        from urllib.error import HTTPError

        def api(url, token):
            if '/customers?' in url:
                raise HTTPError(url, 403, 'Forbidden', None, None)
            return dict(total=0, items=[])

        with patch.object(ecwid_migrate, 'api', api):
            with self.assertRaises(HTTPError):
                ecwid_migrate.extract('95802503', 'synthetic')
            source = ecwid_migrate.extract('95802503', 'synthetic', optional=('customers',))

        class Source:
            def extract(self):
                return source

            def __call__(self, path):
                return dict(total=0, items=[])

        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / 'migration-report.json'
            report.write_text('{}')
            out = Path(tmp) / 'archive'
            summary = capture.capture(out, '95802503', Source(), exports=[('main', [])], include=[report])
            self.assertEqual(summary['customers'], 'unavailable')
            self.assertEqual(summary['limitations'], ['customers endpoint returned HTTP 403; not captured'])
            self.assertEqual(json.loads((out / 'ecwid-customers.json').read_text()),
                             dict(unavailable=True, http_status=403))
            verified = audit.verify_archive_manifest(out)
            self.assertTrue(verified['ok'])
            self.assertLessEqual({'evidence/migration-report.json', 'n8n/main.json', 'capture-summary.json'},
                                 set(verified['verified_files']))

    def test_archive_satisfies_the_retirement_audit(self):
        rows = [order('A'), order('B', 'AWAITING_PAYMENT', 'AWAITING_PROCESSING')]

        class Source:
            def extract(self):
                return dict(store_id='95802503', products=[], customers=[], categories=[], profile={}, orders=[])

            def __call__(self, path):
                offset = int(path.split('offset=')[1].split('&')[0])
                return dict(total=2, items=rows[offset:offset + 1])

        exports = [('mp', [
            dict(id='w', active=False, name='Ecwid Order Updated', nodes=[dict(
                type='n8n-nodes-base.webhook', parameters=dict(path='mushroomprocess/ecwid/order_updated'))]),
            dict(id='r', active=True, name='Fulfillment API', nodes=[dict(parameters=dict(code='ecwid_order_id'))]),
            dict(id='c', active=True, name='Clover webhook', nodes=[]),
            dict(id='x', active=True, name='Unrelated', nodes=[])])]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'archive'
            capture.capture(out, '95802503', Source(), exports=exports)
            self.assertTrue(audit.verify_archive_manifest(out)['ok'])
            flows = audit.inspect_n8n_ecwid_workflows(out)
            self.assertEqual((flows['ok'], flows['writers'], flows['copies']), (True, 1, 3))
            result = audit.inspect_open_ecwid_orders(out)
            self.assertEqual((result['ok'], result['unresolved']), (False, 1))
            entry = dict(order_sha=audit.order_digest(rows[1]),
                         open=dict(decision='abandoned_checkout', reference='R-1'))
            decisions = Path(tmp) / 'd.json'
            decisions.write_text(json.dumps(dict(orders={'B': entry})))
            self.assertTrue(audit.inspect_open_ecwid_orders(out, decisions)['ok'])
            entry['order_sha'] = 'stale'
            decisions.write_text(json.dumps(dict(orders={'B': entry})))
            self.assertFalse(audit.inspect_open_ecwid_orders(out, decisions)['ok'])
            with self.assertRaises(FileExistsError):
                capture.capture(out, '95802503', Source())
            self.assertEqual(os.stat(out / 'source.json').st_mode & 0o777, 0o600)

    def test_writer_classification_is_conservative(self):
        put = dict(name='Clover Poller', nodes=[dict(parameters=dict(url='https://app.ecwid.com/api/v3/x'))])
        self.assertEqual(capture.workflow_role(put), 'ecwid_writer')
        self.assertEqual(capture.workflow_role(dict(name='Daily Report', nodes=[])), 'shared_reporting')


class CouponTests(unittest.TestCase):
    def test_discount_that_already_contains_the_coupon_is_not_counted_twice(self):
        world = Destinations({})
        for raw in (dict(order('A'), total=9, usdTotal=9, discount=1, couponDiscount=1),
                    dict(order('B'), total=9, usdTotal=9, discount=0, couponDiscount=1)):
            source = dict(store_id='95802503', orders=[raw])
            self.assertEqual(reconcile.compile_one(source, raw, world.woo, world.erp)['discount'], '1.00')


class DeferralTests(unittest.TestCase):
    def test_owner_deferral_passes_without_claiming_parity(self):
        record = dict(disposition='deferred', channels=['google_shopping', 'facebook_instagram'],
                      follow_up_issue='RayzorDuff/RootedOps#155', feed_interruption_accepted=True,
                      configuration_preserved=True, identifiers_preserved=True, exports_preserved=True,
                      authorized_by='owner', authorized_at='2026-12-23', reference='R',
                      preserved_archive_reference='private')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'deferral.json'
            path.write_text(json.dumps(record))
            result = audit.evaluate_gates(channel_deferral=path)
            gate = next(g for g in result['gates'] if g['gate'] == 'sales_channels_dispositioned')
            self.assertTrue(gate['ok'])
            self.assertFalse(gate['detail']['parity_verified'])
            self.assertEqual(result['deferred'], ['facebook_instagram', 'google_shopping'])
            for change in (dict(exports_preserved=False), dict(channels=['google_shopping']), dict(reference='')):
                path.write_text(json.dumps(dict(record, **change)))
                self.assertIn('sales_channels_dispositioned',
                              audit.evaluate_gates(channel_deferral=path)['blockers'])


if __name__ == '__main__':
    unittest.main()
