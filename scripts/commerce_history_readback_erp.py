"""Read-only ERP readback of Ecwid history, piped to the bench Python by commerce_history_reconcile.py."""
import json
import re
import sys

import frappe

KEY = re.compile(r'ecwid:[0-9]+:order:[A-Za-z0-9_-]+')


def readback(value):
    """value: {"references": [...]} of processor transaction identities to search for."""
    identities, orders = {}, []
    for row in frappe.get_all('Commerce Migration Identity',
                              fields=['name', 'target_doctype', 'target_name', 'source_payload']):
        identities[row.name] = dict(doctype=row.target_doctype, name=row.target_name)
        match = KEY.search(row.source_payload or '') if row.target_doctype == 'Sales Order' else None
        if match:
            order = frappe.db.get_value('Sales Order', row.target_name,
                                        ['name', 'docstatus', 'grand_total', 'customer'], as_dict=True)
            if order:
                orders.append(dict(order, source_key=match.group(0)))
    # Historical drafts that no identity claims would be duplicated by a later import.
    known = {row['name'] for row in orders}
    marked = frappe.get_all('Sales Order Item', filters=[['description', 'like', '%Historical Ecwid SKU:%']],
                            fields=['parent'])
    unidentified = sorted({row.parent for row in marked if row.parent not in known
                           and frappe.db.get_value('Sales Order', row.parent, 'docstatus') != 2})

    invoices = frappe.get_all('Sales Invoice', filters=[['remarks', 'like', '%ecwid:%:order:%']],
                              fields=['name', 'docstatus', 'grand_total', 'outstanding_amount', 'is_return',
                                      'return_against', 'posting_date', 'remarks'])
    for row in invoices:
        match = KEY.search(row.pop('remarks') or '')
        row['source_key'] = match.group(0) if match else None
    invoices = [row for row in invoices if row['source_key']]
    names = {row['name'] for row in invoices}
    # Invoices raised from a historical order in the ERP interface do not carry its remarks.
    source_of_order = {row['name']: row['source_key'] for row in orders}
    for line in frappe.get_all('Sales Invoice Item', filters={'sales_order': ['in', sorted(source_of_order) or ['']]},
                               fields=['parent', 'sales_order']):
        if line.parent not in names:
            row = frappe.db.get_value('Sales Invoice', line.parent, ['name', 'docstatus', 'grand_total',
                                      'outstanding_amount', 'is_return', 'return_against', 'posting_date'], as_dict=True)
            row['source_key'] = source_of_order[line.sales_order]
            invoices.append(row)
            names.add(line.parent)
    by_invoice = {row['name']: row['source_key'] for row in invoices}
    for row in list(invoices):
        for credit in frappe.get_all('Sales Invoice', filters={'return_against': row['name']},
                                     fields=['name', 'docstatus', 'grand_total', 'outstanding_amount',
                                             'is_return', 'return_against', 'posting_date']):
            if credit.name not in by_invoice:
                invoices.append(dict(credit, source_key=row['source_key']))
                by_invoice[credit.name] = row['source_key']
    payments = []
    allocations = frappe.get_all('Payment Entry Reference',
        filters={'reference_name': ['in', sorted(by_invoice) + sorted(source_of_order) or ['']]},
        fields=['parent', 'reference_name', 'allocated_amount'])
    for line in allocations:
        row = frappe.db.get_value('Payment Entry', line.parent,
                                  ['name', 'docstatus', 'paid_amount', 'payment_type', 'reference_no'], as_dict=True)
        source = by_invoice.get(line.reference_name) or source_of_order.get(line.reference_name)
        payments.append(dict(row, source_key=source, against=line.reference_name))
    references = sorted({str(ref) for ref in value.get('references', []) if str(ref).strip()})
    vouchers = []
    if references:
        for doctype, field in (('Payment Entry', 'reference_no'), ('Journal Entry', 'cheque_no')):
            for row in frappe.get_all(doctype, filters={field: ['in', references], 'docstatus': ['<', 2]},
                                      fields=['name', 'docstatus', field]):
                vouchers.append(dict(doctype=doctype, name=row.name, docstatus=row.docstatus, reference=row[field]))
    documents = sorted(set(source_of_order) | set(by_invoice) | {row['name'] for row in payments}) or ['']
    side_effects = dict(
        stock_ledger_entries=frappe.db.count('Stock Ledger Entry', {'voucher_no': ['in', documents]}),
        queued_emails=frappe.db.count('Email Queue', {'reference_name': ['in', documents]}))
    return dict(identities=identities, sales_orders=orders, unidentified_orders=unidentified, invoices=invoices, payments=payments,
                vouchers=vouchers, side_effects=side_effects)


def main():
    value = json.load(sys.stdin)
    frappe.init(site='erp.danks.store', sites_path='.')
    frappe.connect()
    frappe.set_user('Administrator')
    try:
        frappe.db.rollback()
        frappe.db.sql('START TRANSACTION READ ONLY')
        print(json.dumps(readback(value), default=str))
    finally:
        frappe.db.rollback()
        frappe.destroy()


if __name__ == '__main__':
    main()
