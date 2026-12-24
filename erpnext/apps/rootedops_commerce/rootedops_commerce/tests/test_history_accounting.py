"""Historical Ecwid draft accounting against a real disposable ERPNext site.

The adapter is an operator script, not part of the app. CI mounts it at /opt/history.
"""
import hashlib
import importlib.util
import json
from pathlib import Path
import unittest

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import today

SCRIPTS = Path('/opt/history')


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(SCRIPTS.is_dir(), 'Operator history scripts are not mounted')
class TestHistoryAccounting(IntegrationTestCase):
    def fixture(self):
        run = frappe.generate_hash(length=5)
        if not frappe.db.exists('Item Group', 'All Item Groups'):
            frappe.get_doc(dict(doctype='Item Group', item_group_name='All Item Groups', is_group=1)).insert()
        if not frappe.db.exists('UOM', 'Nos'):
            frappe.get_doc(dict(doctype='UOM', uom_name='Nos', must_be_whole_number=1)).insert()
        if not frappe.db.exists('Warehouse Type', 'Transit'):
            frappe.get_doc(dict(doctype='Warehouse Type', name='Transit')).insert()
        if not frappe.db.exists('Party Type', 'Customer'):
            frappe.get_doc(dict(doctype='Party Type', party_type='Customer', account_type='Receivable')).insert()
        year = today()[:4]
        if not frappe.db.exists('Fiscal Year', {'year_start_date': year + '-01-01', 'year_end_date': year + '-12-31'}):
            frappe.get_doc(dict(doctype='Fiscal Year', year='History ' + year, year_start_date=year + '-01-01',
                                year_end_date=year + '-12-31')).insert()
        company = frappe.get_doc(dict(doctype='Company', company_name='_Test History ' + run, abbr=run.upper(),
                                      default_currency='USD', country='United States',
                                      chart_of_accounts='Standard')).insert().name
        parent = frappe.db.get_value('Account', {'company': company, 'root_type': 'Asset', 'is_group': 1})
        cash, clearing = [frappe.get_doc(dict(doctype='Account', account_name=name, parent_account=parent,
                          company=company, account_type='Cash', account_currency='USD')).insert().name
                          for name in ('History Cash', 'History Clearing')]
        if not frappe.db.exists('Price List', '_Test History USD'):
            frappe.get_doc(dict(doctype='Price List', price_list_name='_Test History USD', currency='USD',
                                selling=1, enabled=1)).insert()
        customer = frappe.get_doc(dict(doctype='Customer', customer_name='History buyer ' + run,
                                       customer_type='Individual')).insert().name
        item = frappe.get_doc(dict(doctype='Item', item_code='_TEST-HISTORY-' + run, item_group='All Item Groups'
                                   if not frappe.db.exists('Item Group', '_Test Commerce Group')
                                   else '_Test Commerce Group', stock_uom='Nos', is_stock_item=0)).insert().name
        order = frappe.get_doc(dict(doctype='Sales Order', company=company, customer=customer, currency='USD',
            conversion_rate=1, selling_price_list='_Test History USD', plc_conversion_rate=1,
            transaction_date=today(), delivery_date=today(), ignore_pricing_rule=1, disable_rounded_total=1,
            items=[dict(item_code=item, qty=2, rate=5, description='Historical Ecwid SKU: synthetic')])).insert()
        source = 'ecwid:95802503:order:native-' + run
        key = hashlib.sha256(source.encode()).hexdigest()
        frappe.get_doc(dict(doctype='Commerce Migration Identity', source_key=key, payload_hash='a' * 64,
                            source_payload=json.dumps(dict(source_key=source)), target_doctype='Sales Order',
                            target_name=order.name)).insert()
        action = dict(id='native-' + run, source_key=source, erp_key=key, sales_order=order.name, total='10.00')
        return action, dict(company=company, cash_account=cash, clover_account=clearing)

    def test_drafts_replay_and_advance_only_after_submission(self):
        adapter, readback = load('commerce_history_accounting_erp'), load('commerce_history_readback_erp')
        action, policy = self.fixture()

        def apply(step, **extra):
            value = dict(actions=[dict(action, step=step, **extra)], policy=policy)
            first, second = adapter.apply(value), adapter.apply(value)
            self.assertEqual((first[0]['result'], second[0]['result']), ('created', 'reused'))
            self.assertEqual(first[0]['name'], second[0]['name'])
            doctype = 'Payment Entry' if 'payment' in step else 'Sales Invoice'
            doc = frappe.get_doc(doctype, first[0]['name'])
            self.assertEqual(doc.docstatus, 0)
            return doc

        frappe.flags.mute_emails = True
        invoice = apply('invoice')
        self.assertEqual((invoice.grand_total, invoice.update_stock, str(invoice.posting_date)), (10, 0, today()))
        money = dict(tender='clover', date=today(), reference='txn-' + action['id'])
        with self.assertRaisesRegex(ValueError, 'Submit the invoice'):
            adapter.apply(dict(actions=[dict(action, step='payment', **money)], policy=policy))
        invoice.submit()
        payment = apply('payment', **money)
        self.assertEqual((payment.paid_to, payment.paid_amount), (policy['clover_account'], 10))
        payment.submit()
        refund = dict(tender='clover', date=today(), reference='refund-' + action['id'])
        credit = apply('credit', **refund)
        self.assertEqual((credit.return_against, credit.grand_total, credit.update_stock), (invoice.name, -10, 0))
        credit.submit()
        paid_out = apply('refund_payment', **refund)
        self.assertEqual((paid_out.payment_type, paid_out.paid_from), ('Pay', policy['clover_account']))
        paid_out.submit()

        state = readback.readback(dict(references=[money['reference'], refund['reference']]))
        source = action['source_key']
        mine = lambda rows: [r for r in rows if r['source_key'] == source]
        self.assertEqual([r['name'] for r in mine(state['sales_orders'])], [action['sales_order']])
        self.assertEqual(len(mine(state['invoices'])), 2)
        self.assertEqual(sorted(r['payment_type'] for r in mine(state['payments'])), ['Pay', 'Receive'])
        self.assertEqual(state['side_effects'], dict(stock_ledger_entries=0, queued_emails=0))
        self.assertNotIn(action['sales_order'], state['unidentified_orders'])

        # A second order cannot reuse a transaction that already has a voucher.
        other, other_policy = self.fixture()
        adapter.apply(dict(actions=[dict(other, step='invoice')], policy=other_policy))
        name = adapter.apply(dict(actions=[dict(other, step='invoice')], policy=other_policy))[0]['name']
        frappe.get_doc('Sales Invoice', name).submit()
        with self.assertRaisesRegex(ValueError, 'already has a voucher'):
            adapter._unused_reference(policy['company'], money['reference'])
