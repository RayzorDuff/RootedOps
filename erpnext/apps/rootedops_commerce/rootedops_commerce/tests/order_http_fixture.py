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
    codes = ['ERP-SYN-1', 'ERP-SYN-2', 'ERP-SYN-3']
    lines = [dict(line_id=str(i), erp_item_code=code, quantity=1)
             for i, code in enumerate(codes, 1)]
    event = dict(provider='woocommerce', site_key='shop-test.danks.store',
                 external_order_id='710', external_customer_id=None,
                 order_intake_mode='reviewed_mapping', revision=1, status='processing',
                 payment_processor='no_payment_required', processor_payment_id=None,
                 refunds=[], currency='USD', total='0.00', commercial_sha256='a' * 64, lines=lines,
                 commercial=dict(line_totals={r['line_id']: '0.00' for r in lines},
                                 zero_balance_discount=dict(
                                     line_subtotals={r['line_id']: '9.95' for r in lines}),
                                 shipping='0.00', tax='0.00'))
    reviewed = dict(commercial_sha256=event['commercial_sha256'], treatment='owner_distribution',
                    review_reference='NATIVE-CI-071')
    frappe.conf.commerce_zero_balance_fixture = {'710': reviewed}
    day = nowdate()
    draft = dict(customer='Native Woo Guest', company='Native Woo Fixture', currency='USD',
                 conversion_rate=1, selling_price_list='Native Woo USD', transaction_date=day,
                 delivery_date=day, ignore_pricing_rule=1, docstatus=0, taxes=[],
                 items=[dict(item_code=code, qty=1, rate='0.00') for code in codes])
    try:
        for code in codes:
            if not frappe.db.exists('Item', code):
                frappe.get_doc(dict(doctype='Item', item_code=code, item_name=code,
                                    item_group='Native Fixture Items', stock_uom='Nos', is_stock_item=0)).insert()
            frappe.get_doc(dict(doctype='Item Price', price_list='Native Woo USD',
                                item_code=code, price_list_rate=9.95)).insert()
        document = stage_order(json.dumps(dict(event=event, reviewed_draft=draft)))
        order = frappe.get_doc('Sales Order', document['sales_order'])
        assert order.total == order.net_total == order.grand_total == 0
        assert len(order.items) == 3
        for row in order.items:
            assert (row.qty, row.rate, row.price_list_rate, row.discount_amount,
                    row.discount_percentage, row.is_free_item) == (1, 0, 9.95, 9.95, 100, 0)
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


def verify_history_pair():
    """Bind a real disposable Woo readback to a prior draft and retry twice."""
    import base64
    import hashlib
    import json
    from rootedops_commerce.external_receipt import canonical
    from rootedops_commerce.history_drafts import fingerprint, rehearse

    if os.environ.get('COMMERCE_NATIVE_CI') != '1' or frappe.local.site != 'erp-test.danks.store':
        raise ValueError('Disposable native CI only')
    row = json.loads(base64.b64decode(os.environ['SYNTHETIC_HISTORY_PAIR'], validate=True))
    assert row['source_key'].startswith('synthetic-history-') and row['woo_id'] > 0
    assert (row['currency'], row['total'], row['date']) == ('USD', '30.91', '2025-01-01')
    frappe.flags.mute_emails = True
    try:
        customer = 'Native Woo Guest'
        order = frappe.get_doc(dict(doctype='Sales Order', company='Native Woo Fixture',
            customer=customer, transaction_date=row['date'], delivery_date=row['date'],
            selling_price_list='Native Woo USD', currency='USD', ignore_pricing_rule=1,
            items=[dict(item_code='ERP-SYN-1', qty=1, rate=row['total'])])).insert()
        key = hashlib.sha256(row['source_key'].encode()).hexdigest()
        payload = hashlib.sha256(canonical(row)).hexdigest()
        frappe.get_doc(dict(doctype='Commerce Migration Identity', source_key=key,
            payload_hash=payload, source_payload=json.dumps(row), target_doctype='Sales Order',
            target_name=order.name)).insert()
        prior = dict(woo_id=row['woo_id'], sales_order=order.name, payload_hash=payload,
                     draft_hash=fingerprint(frappe.get_doc('Sales Order', order.name)))
        packet = dict(orders=[dict(erp_key=key, erp_customer=customer, currency=row['currency'],
                                   total=row['total'], prior=prior, drafts=[])])
        approval = hashlib.sha256(canonical(packet)).hexdigest()
        kinds = ['Sales Order', 'Sales Invoice', 'Payment Entry', 'Stock Ledger Entry', 'Email Queue']
        before = [frappe.db.count(kind) for kind in kinds]
        assert rehearse(packet, approval) == rehearse(packet, approval) == [{'documents': []}]
        assert before == [frappe.db.count(kind) for kind in kinds]
        print('Native Woo to ERP historical pair replay verified')
    finally:
        frappe.db.rollback()


def _disposable():
    if os.environ.get('COMMERCE_NATIVE_CI') != '1' or frappe.local.site != 'erp-test.danks.store':
        raise ValueError('Disposable native CI only')


def setup_taxed_cash(shipping_item):
    """Books for one taxed cash order: fiscal year, tax liability, cash box and the shipping Item."""
    import json
    from datetime import date

    from frappe.utils import today

    _disposable()
    day, company = today(), 'Native Woo Fixture'
    year = date.fromisoformat(day).year
    if not frappe.db.exists('Fiscal Year', {'year_start_date': ('<=', day), 'year_end_date': ('>=', day), 'disabled': 0}):
        frappe.get_doc(dict(doctype='Fiscal Year', year=f'Synthetic {year}', year_start_date=f'{year}-01-01',
                            year_end_date=f'{year}-12-31')).insert()

    def account(name, root, kind):
        parent = frappe.db.get_value('Account', {'company': company, 'root_type': root, 'is_group': 1})
        return frappe.get_doc(dict(doctype='Account', account_name=name, parent_account=parent, company=company,
                                   account_type=kind, account_currency='USD')).insert().name

    result = dict(tax=account('Synthetic Sales Tax', 'Liability', 'Tax'),
                  cash=account('Synthetic Cash Box', 'Asset', 'Cash'))
    frappe.get_doc(dict(doctype='Item', item_code=shipping_item, item_name='Synthetic shipping',
                        item_group='Native Fixture Items', stock_uom='Nos', is_stock_item=0)).insert()
    frappe.db.commit()
    print(json.dumps(result))


def ledger(accounts):
    """Debit less credit of each account over all posted vouchers."""
    import json

    _disposable()
    result = {}
    for account in accounts:
        rows = frappe.get_all('GL Entry', filters={'account': account, 'is_cancelled': 0},
                              fields=['debit', 'credit'], limit_page_length=0)
        result[account] = str(round(sum(row.debit - row.credit for row in rows), 2))
    print(json.dumps(result))


def refund_line(invoice, item, tax, cash_account):
    """A refund as the accountant enters it: a native credit note for one line and the cash paid back.

    The reviewed tax is an "Actual" charge, which ERPNext does not prorate on a partial return, so the
    refunded tax amount is entered on the credit note.
    """
    import json

    from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

    _disposable()
    # ERPNext's installer marks customers as receivable; this minimal site may not have it, and without it
    # ERPNext books a payment to a customer with the wrong sign.
    found = frappe.db.get_value('Party Type', 'Customer', 'account_type')
    frappe.db.set_value('Party Type', 'Customer', 'account_type', 'Receivable')
    frappe.clear_cache()
    note = make_sales_return(invoice)
    note.set('items', [row for row in note.items if row.item_code == item])
    note.update_stock = 0
    for row in note.taxes:
        row.tax_amount = -float(tax)
    note.insert()
    note.submit()
    # Depending on the site's settings the credit balance stays on the credit note or moves to the invoice.
    note.reload()
    owed = note if note.outstanding_amount < 0 else frappe.get_doc('Sales Invoice', invoice)
    amount = -note.grand_total
    payment = frappe.get_doc(dict(
        doctype='Payment Entry', payment_type='Pay', company=note.company, posting_date=note.posting_date,
        party_type='Customer', party=note.customer, paid_from=cash_account, paid_to=note.debit_to,
        paid_amount=amount, received_amount=amount, source_exchange_rate=1, target_exchange_rate=1,
        reference_no='synthetic-refund', reference_date=note.posting_date,
        references=[dict(reference_doctype='Sales Invoice', reference_name=owed.name, allocated_amount=-amount)]))
    payment.insert()
    try:
        payment.submit()
    except frappe.ValidationError:
        payment.reload()
        lines = [{key: row.get(key) for key in ('account', 'debit', 'credit', 'against', 'against_voucher')}
                 for row in payment.build_gl_map()]
        # The end of the output is what a failed bench command shows.
        raise AssertionError(f'ledger lines {lines}; credit note outstanding {note.outstanding_amount}; owed {owed.name}; '
                             f'references {[(r.reference_name, r.allocated_amount) for r in payment.references]}')
    frappe.db.commit()
    print(json.dumps(dict(credit_note=note.name, payment=payment.name, customer_account_type_before=found)))


def setup_publisher(email):
    """The browser operator as an ERPNext user who may review tax classifications."""
    _disposable()
    # Provisioning creates this role on an installation. ERPNext accepts an operator's classification only from a
    # user that holds it; the Administrator of this disposable site holds every role that exists.
    if not frappe.db.exists('Role', 'RootedOps Catalog Requests'):
        frappe.get_doc(dict(doctype='Role', role_name='RootedOps Catalog Requests', desk_access=0)).insert()
    frappe.get_doc(dict(doctype='User', email=email, first_name='Synthetic manager', send_welcome_email=0,
                        roles=[dict(role='Accounts Manager')])).insert()
    frappe.db.commit()
    frappe.clear_cache()
