"""Native Purchase Receipts through the read-only contract (#1, MushroomProcess #84). Synthetic records only."""
import json
from unittest.mock import patch

import frappe
from erpnext.stock.doctype.purchase_receipt.purchase_receipt import make_purchase_return
from frappe.tests import IntegrationTestCase
from frappe.utils import today

from rootedops_commerce.purchase_receipts import list_lines


def make(doctype, **values):
    return frappe.get_doc(dict(doctype=doctype, **values)).insert()


class TestPurchaseReceipts(IntegrationTestCase):
    def setUp(self):
        super().setUp()
        # The site date, which can differ from the date of the host.
        self.day = day = today()
        frappe.set_user('Administrator')
        run = frappe.generate_hash(length=6)
        # A new site has batch tracking off. Put it back after each test.
        setting = ('Stock Settings', 'enable_serial_and_batch_no_for_item')
        self.addCleanup(frappe.db.set_single_value, *setting, frappe.db.get_single_value(*setting) or 0)
        frappe.db.set_single_value(*setting, 1)
        if not frappe.db.exists('Fiscal Year', {'year_start_date': ('<=', day), 'year_end_date': ('>=', day)}):
            make('Fiscal Year', year=f'Synthetic Receipts {day[:4]}', year_start_date=f'{day[:4]}-01-01',
                 year_end_date=f'{day[:4]}-12-31')
        if not frappe.db.exists('Warehouse Type', 'Transit'):
            fields = {'name': 'Transit'}
            autoname = frappe.get_meta('Warehouse Type').autoname or ''
            if autoname.startswith('field:'):
                fields[autoname.split(':', 1)[1]] = 'Transit'
            make('Warehouse Type', **fields)
        if not frappe.db.exists('Party Type', 'Supplier'):
            make('Party Type', party_type='Supplier', account_type='Payable')
        for name in ('Bag', 'Pound'):
            if not frappe.db.exists('UOM', name):
                make('UOM', uom_name=name)
        for doctype, field, name in (('Item Group', 'item_group_name', 'All Item Groups'),
                                     ('Supplier Group', 'supplier_group_name', 'All Supplier Groups')):
            if not frappe.db.exists(doctype, name):
                make(doctype, **{field: name, 'is_group': 1})
        for doctype, field, parent, root in (
                ('Item Group', 'item_group_name', 'parent_item_group', 'All Item Groups'),
                ('Supplier Group', 'supplier_group_name', 'parent_supplier_group', 'All Supplier Groups')):
            if not frappe.db.exists(doctype, '_Test Receipts'):
                make(doctype, **{field: '_Test Receipts', parent: root, 'is_group': 0})
        self.company = make('Company', company_name='Synthetic Receipts ' + run, abbr=run.upper(), default_currency='USD',
                            country='United States', chart_of_accounts='Standard')
        self.supplier = make('Supplier', supplier_name='Synthetic Supplier ' + run, supplier_group='_Test Receipts').name
        self.item = make('Item', item_code='SYN-RCPT-' + run, item_name='Synthetic soy hulls', item_group='_Test Receipts',
                         stock_uom='Pound', is_stock_item=1, has_batch_no=1, create_new_batch=0,
                         uoms=[dict(uom='Bag', conversion_factor=50)]).name
        self.batch = make('Batch', item=self.item, batch_id='SYN-BATCH-' + run).name
        self.warehouse = frappe.db.get_value('Warehouse', dict(company=self.company.name, is_group=0,
                                                               warehouse_name='Stores'))
        frappe.conf.mp_purchase_receipt_read_enabled = 1
        self.addCleanup(frappe.conf.pop, 'mp_purchase_receipt_read_enabled', None)
        self.addCleanup(frappe.set_user, 'Administrator')

    def receive(self):
        receipt = make('Purchase Receipt', company=self.company.name, supplier=self.supplier, currency='USD',
                       conversion_rate=1, posting_date=self.day, posting_time='09:30:00', set_posting_time=1,
                       items=[dict(item_code=self.item, qty=2, received_qty=2, uom='Bag', conversion_factor=50, rate=1,
                                   warehouse=self.warehouse, use_serial_batch_fields=1, batch_no=self.batch)])
        receipt.submit()
        return receipt

    def lines(self):
        return list_lines(json.dumps(dict(company=self.company.name, posted_from=self.day, posted_to=self.day,
                                          item_codes=[self.item])))['lines']

    def test_receipt_return_and_cancellation(self):
        receipt = self.receive()
        before = frappe.db.count('Stock Ledger Entry')
        line, = self.lines()
        self.assertEqual(
            (receipt.name, receipt.items[0].name, 1, '2', 'Bag', '50', '100', 'Pound', '0', self.supplier, self.warehouse,
             '09:30:00'),
            tuple(line[key] for key in ('receipt', 'row', 'docstatus', 'qty', 'uom', 'conversion_factor', 'stock_qty',
                                        'stock_uom', 'returned_qty', 'supplier', 'warehouse', 'posting_time')))
        self.assertEqual([dict(batch_no=self.batch, stock_qty='100')], line['batches'])
        self.assertEqual(before, frappe.db.count('Stock Ledger Entry'))
        draft = make_purchase_return(receipt.name)
        # A return posts after its receipt. The current time fails whenever the site clock has not reached 09:30.
        draft.update(dict(set_posting_time=1, posting_date=self.day, posting_time='10:30:00'))
        draft.items[0].update(dict(qty=-1, received_qty=-1, stock_qty=-50, serial_and_batch_bundle=None,
                                   use_serial_batch_fields=1, batch_no=self.batch))
        draft.insert()
        self.assertEqual('0', self.lines()[0]['returned_qty'])
        draft.submit()
        returned, = self.lines()
        self.assertEqual(('1', '2'), (returned['returned_qty'], returned['qty']))
        draft.cancel()
        receipt.reload()
        receipt.cancel()
        cancelled, = self.lines()
        self.assertEqual((2, '0', line['source_key']), tuple(cancelled[k] for k in ('docstatus', 'returned_qty', 'source_key')))

    def test_disabled_and_unauthorized_readers_are_refused(self):
        with patch.dict(frappe.conf, {'mp_purchase_receipt_read_enabled': 0}), self.assertRaises(frappe.ValidationError):
            self.lines()
        frappe.set_user('Guest')
        with self.assertRaises(frappe.PermissionError):
            self.lines()
