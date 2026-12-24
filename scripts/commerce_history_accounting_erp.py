"""Create DRAFT accounting for reviewed historical Ecwid sales, one step per order.

Piped to the bench Python by commerce_history_reconcile.py. Nothing is submitted: the accountant
submits each draft in ERPNext, and the next preview offers the following step. Every draft has its
own migration identity, so repeating a run returns the existing document.
"""
import hashlib
import json
import sys
from decimal import Decimal

import frappe

STEPS = ('invoice', 'payment', 'credit', 'refund_payment')


def money(value):
    return Decimal(str(value)).quantize(Decimal('0.01'))


def step_key(erp_key, step):
    return hashlib.sha256(f'{erp_key}:{step}'.encode()).hexdigest()


def _account(name, company):
    account = frappe.get_doc('Account', name)
    if account.company != company or account.is_group or account.disabled:
        raise ValueError('Reviewed account does not belong to the company or cannot be posted: ' + name)
    return account.name


def _unused_reference(company, reference):
    if (frappe.db.exists('Payment Entry', {'company': company, 'reference_no': reference, 'docstatus': ['<', 2]})
            or frappe.db.exists('Journal Entry', {'company': company, 'cheque_no': reference, 'docstatus': ['<', 2]})):
        raise ValueError('This transaction reference already has a voucher; record it as already_booked')


def _invoice(action, order):
    if (frappe.db.exists('Sales Invoice', {'remarks': ['like', '%' + action['source_key'] + '%'], 'docstatus': ['<', 2]})
            or frappe.db.exists('Sales Invoice Item', {'sales_order': order.name, 'docstatus': ['<', 2]})):
        raise ValueError('An invoice already exists for this historical order')
    day = str(order.transaction_date)
    values = dict(doctype='Sales Invoice', company=order.company, customer=order.customer, currency=order.currency,
                  conversion_rate=1, selling_price_list=order.selling_price_list, set_posting_time=1,
                  posting_date=day, due_date=day, update_stock=0, ignore_pricing_rule=1, disable_rounded_total=1,
                  taxes_and_charges='', payment_terms_template='',
                  items=[dict(item_code=r.item_code, qty=r.qty, rate=r.rate, description=r.description)
                         for r in order.items],
                  taxes=[dict(charge_type=r.charge_type, account_head=r.account_head, description=r.description,
                              tax_amount=r.tax_amount) for r in order.taxes],
                  remarks='History only ' + action['source_key'])
    return values


def _payment(action, order, policy, invoice):
    company = order.company
    account = _account(policy[action['tender'] + '_account'], company)
    refund = action['step'] == 'refund_payment'
    total = money(action['total'])
    outstanding = money(invoice.outstanding_amount)
    if outstanding != (-total if refund else total):
        raise ValueError('The invoice balance differs from the historical amount; reconcile it first')
    _unused_reference(company, action['reference'])
    return dict(doctype='Payment Entry', company=company, payment_type='Pay' if refund else 'Receive',
                party_type='Customer', party=order.customer,
                paid_from=account if refund else invoice.debit_to,
                paid_to=invoice.debit_to if refund else account,
                paid_amount=float(total), received_amount=float(total), reference_no=action['reference'],
                reference_date=action['date'], posting_date=action['date'],
                references=[dict(reference_doctype='Sales Invoice', reference_name=invoice.name,
                                 allocated_amount=float(-total if refund else total))],
                remarks='History only ' + action['source_key'])


def _submitted(erp_key, step):
    identity = frappe.db.get_value('Commerce Migration Identity', step_key(erp_key, step),
                                   'target_name')
    if not identity:
        raise ValueError(f'The {step} draft does not exist yet')
    doc = frappe.get_doc('Sales Invoice', identity)
    if doc.docstatus != 1:
        raise ValueError(f'Submit the {step} draft in ERPNext first')
    return doc


def _create(action, policy):
    step, erp_key = action['step'], action['erp_key']
    order = frappe.get_doc('Sales Order', action['sales_order'])
    if order.docstatus != 0 or money(order.grand_total) != money(action['total']):
        raise ValueError('The historical draft order changed; reconcile before posting')
    if step == 'invoice':
        doc = frappe.get_doc(_invoice(action, order)).insert()
    elif step == 'payment':
        doc = frappe.get_doc(_payment(action, order, policy, _submitted(erp_key, 'invoice'))).insert()
    elif step == 'refund_payment':
        doc = frappe.get_doc(_payment(action, order, policy, _submitted(erp_key, 'credit'))).insert()
    else:
        from erpnext.controllers.sales_and_purchase_return import make_return_doc
        invoice = _submitted(erp_key, 'invoice')
        if frappe.db.exists('Sales Invoice', {'return_against': invoice.name, 'docstatus': ['<', 2]}):
            raise ValueError('A return already exists for this invoice')
        doc = make_return_doc('Sales Invoice', invoice.name)
        doc.set_posting_time = 1
        doc.posting_date = doc.due_date = action['date']
        doc.payment_schedule = []
        doc.payment_terms_template = ''
        doc.update_stock = 0
        doc.ignore_pricing_rule = 1
        doc.remarks = 'History only ' + action['source_key'] + ' refund ' + action['reference']
        doc.insert()
    doc.reload()
    if doc.doctype == 'Payment Entry':
        amount, expected = doc.paid_amount, money(action['total'])
    else:
        amount = doc.grand_total
        expected = -money(action['total']) if step == 'credit' else money(action['total'])
    if doc.docstatus != 0 or doc.get('update_stock') or money(amount) != expected:
        raise ValueError('ERP draft differs from the historical amount')
    return doc


def apply(value):
    """value: {"actions": [...], "policy": {...}}. The caller commits or rolls back."""
    counts = {kind: frappe.db.count(kind) for kind in ('Stock Ledger Entry', 'Email Queue', 'GL Entry')}
    results = []
    for action in value['actions']:
        if action['step'] not in STEPS:
            raise ValueError('Unknown accounting step')
        key = step_key(action['erp_key'], action['step'])
        payload = json.dumps(action, sort_keys=True, separators=(',', ':'))
        fingerprint = hashlib.sha256(payload.encode()).hexdigest()
        if frappe.db.exists('Commerce Migration Identity', key):
            old = frappe.get_doc('Commerce Migration Identity', key)
            if old.payload_hash != fingerprint or not frappe.db.exists(old.target_doctype, old.target_name):
                raise ValueError('Existing draft was built from different evidence; reconcile order ' + action['id'])
            results.append(dict(id=action['id'], step=action['step'], name=old.target_name, result='reused'))
            continue
        try:
            doc = _create(action, value['policy'])
        except (ValueError, frappe.ValidationError) as error:
            raise ValueError(f"Order {action['id']} {action['step']}: {error}") from None
        frappe.get_doc(dict(doctype='Commerce Migration Identity', source_key=key, payload_hash=fingerprint,
                            source_payload=payload, target_doctype=doc.doctype, target_name=doc.name)).insert()
        results.append(dict(id=action['id'], step=action['step'], name=doc.name, result='created'))
    if any(frappe.db.count(kind) != count for kind, count in counts.items()):
        raise ValueError('Unexpected posting, stock movement or notification')
    return results


def main():
    value = json.load(sys.stdin)
    frappe.init(site='erp.danks.store', sites_path='.')
    frappe.connect()
    frappe.set_user('Administrator')
    frappe.flags.mute_emails = True
    try:
        results = apply(value)
        if value.get('dry_run'):
            frappe.db.rollback()
        else:
            frappe.db.commit()
        print(json.dumps(results))
    finally:
        frappe.db.rollback()
        frappe.destroy()


if __name__ == '__main__':
    main()
