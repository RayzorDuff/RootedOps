"""Provision deterministic records in the disposable shared-stack CI site."""
import os
import frappe


def setup():
    if os.environ.get('COMMERCE_NATIVE_CI') != '1' or frappe.local.site != 'erp-test.danks.store':
        raise ValueError('Disposable native CI only')
    if not frappe.db.exists('Warehouse Type', 'Transit'):
        fields = {'doctype': 'Warehouse Type', 'name': 'Transit'}
        autoname = frappe.get_meta('Warehouse Type').autoname or ''
        if autoname.startswith('field:'):
            fields[autoname.split(':', 1)[1]] = 'Transit'
        frappe.get_doc(fields).insert()
    frappe.get_doc(dict(doctype='Company', company_name='Native Woo Fixture', abbr='NWF',
                        default_currency='USD', country='United States',
                        chart_of_accounts='Standard')).insert()
    frappe.get_doc(dict(doctype='Price List', price_list_name='Native Woo USD',
                        currency='USD', selling=1, enabled=1)).insert()
    frappe.get_doc(dict(doctype='Customer', customer_name='Native Woo Guest',
                        customer_type='Individual')).insert()
    if not frappe.db.exists('Item Group', 'All Item Groups'):
        frappe.get_doc(dict(doctype='Item Group', item_group_name='All Item Groups', is_group=1)).insert()
    frappe.get_doc(dict(doctype='Item Group', item_group_name='Native Fixture Items',
                        parent_item_group='All Item Groups')).insert()
    if not frappe.db.exists('UOM', 'Nos'):
        frappe.get_doc(dict(doctype='UOM', uom_name='Nos', must_be_whole_number=1)).insert()
    frappe.get_doc(dict(doctype='Item', item_code='ERP-SYN-1', item_name='Native Woo Item',
                        item_group='Native Fixture Items', stock_uom='Nos', is_stock_item=0)).insert()
    user = frappe.get_doc('User', 'Administrator')
    user.api_key = 'synthetic-native-woo-key'
    user.api_secret = 'synthetic-native-woo-secret'
    user.save()


def verify_zero_balance():
    """Use real Frappe transactions and ERPNext's native Sales Order mapper."""
    import json

    from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice
    from frappe.utils import nowdate
    from rootedops_commerce.order_service import stage_order
    from rootedops_commerce.zero_balance import attach

    if os.environ.get('COMMERCE_NATIVE_CI') != '1' or frappe.local.site != 'erp-test.danks.store':
        raise ValueError('Disposable native CI only')
    event = dict(provider='woocommerce', site_key='shop-test.danks.store',
                 external_order_id='710', external_customer_id=None,
                 order_intake_mode='reviewed_mapping', revision=1, status='processing',
                 payment_processor='no_payment_required', processor_payment_id=None,
                 refunds=[], currency='USD', total='0.00', commercial_sha256='a' * 64,
                 lines=[dict(line_id='1', erp_item_code='ERP-SYN-1', quantity=2)],
                 commercial=dict(line_totals={'1': '0.00'}, shipping='0.00', tax='0.00'))
    reviewed = dict(commercial_sha256=event['commercial_sha256'], treatment='owner_distribution',
                    review_reference='NATIVE-CI-071')
    frappe.conf.commerce_zero_balance_fixture = {'710': reviewed}
    day = nowdate()
    draft = dict(customer='Native Woo Guest', company='Native Woo Fixture', currency='USD',
                 conversion_rate=1, selling_price_list='Native Woo USD', transaction_date=day,
                 delivery_date=day, ignore_pricing_rule=1, docstatus=0, taxes=[],
                 items=[dict(item_code='ERP-SYN-1', qty=2, rate='0.00')])
    try:
        document = stage_order(json.dumps(dict(event=event, reviewed_draft=draft)))
        order = frappe.get_doc('Sales Order', document['sales_order'])
        order.submit()
        invoice = make_sales_invoice(order.name)
        invoice.update_stock = 0
        invoice.insert()
        invoice.submit()
        reviewed['sales_invoice'] = invoice.name
        proof = attach(json.dumps(event))
        assert proof == attach(json.dumps(event))
        assert proof['classification'] == 'verified_no_payment_required'
        assert proof['sales_invoice'] == invoice.name
        assert not frappe.db.get_value('Commerce Order State', document['source_key'], 'payment_entry')
        assert not frappe.db.exists('Stock Ledger Entry', {'voucher_type': 'Sales Invoice', 'voucher_no': invoice.name})
        print('Native zero-balance order and invoice evidence verified')
    finally:
        frappe.db.rollback()
