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
        receipt = lock_receipt('ecwid_history_drafts', [row['erp_key']], row)
        if receipt.result:
            result = json.loads(receipt.result)
        else:
            if frappe.db.exists('Commerce Migration Identity', row['erp_key']):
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
