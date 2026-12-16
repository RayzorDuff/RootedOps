"""Private bench-only draft rehearsal. Caller owns transaction rollback on error."""
from decimal import Decimal
import hashlib
import json

import frappe
from rootedops_commerce.external_receipt import canonical, finish, lock_receipt


def fingerprint(doc):
    return hashlib.sha256(canonical(json.loads(frappe.as_json(doc.as_dict())))).hexdigest()


def rehearse(packet, approved):
    if (frappe.local.site != 'erp-test.danks.store' or not frappe.conf.get('allow_tests')
            or not frappe.flags.mute_emails or frappe.session.user != 'Administrator'
            or hashlib.sha256(canonical(packet)).hexdigest() != approved):
        raise ValueError('Isolated muted rehearsal and exact review required')
    output = []
    for row in packet['orders']:
        if any(d['doctype'] not in ('Sales Order', 'Sales Invoice', 'Payment Entry')
               or d['docstatus'] != 0 or d.get('update_stock') for d in row['drafts']):
            raise ValueError('Credit, posting or stock requires separate review')
        prior = row.get('prior')
        if prior:
            identity = frappe.get_doc('Commerce Migration Identity', row['erp_key'], for_update=True)
            order = frappe.get_doc('Sales Order', prior['sales_order'], for_update=True)
            if (identity.target_doctype != 'Sales Order' or identity.target_name != order.name
                    or identity.payload_hash != prior['payload_hash'] or order.docstatus != 0
                    or order.customer != row['erp_customer'] or order.currency != row['currency']
                    or Decimal(str(order.grand_total)) != Decimal(row['total'])
                    or fingerprint(order) != prior['draft_hash']
                    or frappe.db.exists('Sales Invoice Item', {'sales_order': order.name})):
                raise ValueError('Prior draft changed or already invoiced')
        receipt = lock_receipt('ecwid_history_drafts', [row['erp_key']], row)
        if receipt.result:
            result = json.loads(receipt.result)
        else:
            if not prior and frappe.db.exists('Commerce Migration Identity', row['erp_key']):
                raise ValueError('Existing migration requires review')
            result = {'documents': []}
            for values in row['drafts']:
                entry = values['doctype'] == 'Payment Entry'
                if entry:
                    ref = values['reference_no']
                    if frappe.db.exists('Payment Entry', dict(company=values['company'], reference_no=ref)):
                        raise ValueError('Existing receipt requires review')
                doc = frappe.get_doc(json.loads(canonical(values))).insert()
                doc.reload()
                amount = doc.paid_amount if entry else doc.grand_total
                if (doc.docstatus or doc.get('update_stock') or Decimal(str(amount)) != Decimal(row['total'])
                        or str(doc.get('posting_date') or doc.get('transaction_date')) !=
                        (values.get('posting_date') or values.get('transaction_date'))):
                    raise ValueError('Native draft differs from historical evidence')
                result['documents'].append([doc.doctype, doc.name, fingerprint(doc)])
            finish(receipt, result)
        for kind, name, expected in result['documents']:
            if fingerprint(frappe.get_doc(kind, name)) != expected:
                raise ValueError('Historical draft changed')
        output.append(result)
    return output


def rehearse_credit(review, approved):
    """Second phase only, against a posted, separately verified original invoice."""
    from datetime import date
    from rootedops_commerce.tax_contract import _money
    from erpnext.controllers.sales_and_purchase_return import make_return_doc

    if (frappe.local.site != 'erp-test.danks.store' or not frappe.conf.get('allow_tests')
            or not frappe.flags.mute_emails or frappe.session.user != 'Administrator'
            or hashlib.sha256(canonical(review)).hexdigest() != approved):
        raise ValueError('Isolated muted credit rehearsal and exact review required')
    invoice = frappe.get_doc('Sales Invoice', review['invoice'], for_update=True)
    amount = _money(review['amount'])
    day = date.fromisoformat(review['posting_date'])
    if (not amount or invoice.docstatus != 1 or invoice.is_return or invoice.update_stock
            or invoice.company != review['company'] or invoice.customer != review['customer']
            or invoice.currency != review['currency'] or fingerprint(invoice) != review['invoice_hash']
            or day < date.fromisoformat(str(invoice.posting_date)) or review['period_open'] is not True
            or not review['refund_id'].strip() or not review['source_key'].strip()
            or review['existing_matches'] != [] or amount > _money(invoice.grand_total)):
        raise ValueError('Credit requires original sale, refund and period reconciliation')
    claim = lock_receipt('ecwid_credit', [invoice.company, review['refund_id']], review)
    if claim.result:
        prior = json.loads(claim.result)
        if fingerprint(frappe.get_doc('Sales Invoice', prior['credit'])) != prior['hash']:
            raise ValueError('Existing credit changed')
        return prior
    if frappe.db.exists('Sales Invoice', {'return_against': invoice.name}):
        raise ValueError('Existing return requires review')
    from rootedops_commerce.routine_order import align_invoice_dates
    credit = make_return_doc('Sales Invoice', invoice.name)
    credit.update_stock = 0
    align_invoice_dates(credit, day.isoformat(), immediate_payment=False)
    credit.ignore_pricing_rule = 1
    credit.remarks = 'Historical credit ' + review['source_key'] + ' ' + review['refund_id']
    quantities = review['quantities']
    if not quantities or set(quantities) - {r.name for r in invoice.items}:
        raise ValueError('Original invoice line identities required')
    selected = []
    for line in credit.items:
        if line.sales_invoice_item in quantities:
            qty = Decimal(str(quantities[line.sales_invoice_item]))
            if not qty.is_finite() or not 0 < qty <= abs(Decimal(str(line.qty))):
                raise ValueError('Invalid return quantity')
            line.qty = -float(qty)
            selected.append(line)
    if len(selected) != len(quantities):
        raise ValueError('Return line linkage changed')
    credit.set('items', selected)
    credit.insert()
    credit = frappe.get_doc('Sales Invoice', credit.name)
    if (credit.docstatus != 0 or not credit.is_return or credit.return_against != invoice.name
            or credit.update_stock or str(credit.posting_date) != day.isoformat()
            or Decimal(str(credit.grand_total)) != -amount
            or Decimal(str(credit.total_taxes_and_charges)) != -_money(review['charges'])
            or fingerprint(frappe.get_doc('Sales Invoice', invoice.name)) != review['invoice_hash']):
        raise ValueError('Credit allocation differs from review, roll back')
    return finish(claim, dict(credit=credit.name, hash=fingerprint(credit)))
