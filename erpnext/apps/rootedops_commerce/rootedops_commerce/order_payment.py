"""The native Payment Entry for the full payment of one order's Sales Invoice into a reviewed GL account.

ERPNext's get_payment_entry is a form helper. Whatever account it is given, it also puts the company's default Bank
Account on the payment and reads its bank details with the caller's rights. For cash or processor clearing that bank is
wrong, and the order worker may not read bank details. The document itself needs neither: ERPNext's own validation,
allocation, exchange rate and ledger posting run on insert and submit as for any other Payment Entry.
"""
import frappe


def receive_payment(invoice, account, day, reference, mode_of_payment=None):
    """An unsaved receipt of everything that is outstanding. The caller inserts and submits it with its own rights."""
    from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions

    invoice = frappe.get_doc('Sales Invoice', invoice.name)  # as submitted, with its balance
    if invoice.docstatus != 1 or invoice.is_return or invoice.outstanding_amount <= 0:
        raise ValueError('A submitted unpaid invoice is required')
    outstanding = invoice.outstanding_amount
    payment = frappe.new_doc('Payment Entry')
    payment.update(dict(
        payment_type='Receive', company=invoice.company, posting_date=day, reference_date=day, reference_no=reference,
        mode_of_payment=mode_of_payment or invoice.get('mode_of_payment'), party_type='Customer', party=invoice.customer,
        contact_person=invoice.get('contact_person'), letter_head=invoice.get('letter_head'), cost_center=invoice.get('cost_center'),
        project=invoice.get('project') or next((line.project for line in invoice.items if line.get('project')), None),
        paid_from=invoice.debit_to, paid_from_account_currency=invoice.party_account_currency,
        paid_to=account, paid_to_account_currency=frappe.db.get_value('Account', account, 'account_currency'),
        paid_amount=outstanding, received_amount=outstanding))
    for name in get_accounting_dimensions():
        payment.set(name, invoice.get(name))
    reference_row = dict(reference_doctype='Sales Invoice', reference_name=invoice.name, due_date=invoice.due_date,
                         total_amount=invoice.grand_total, outstanding_amount=outstanding)
    terms = invoice.get('payment_schedule') or []
    if invoice.get('payment_terms_template') and frappe.db.get_value(
            'Payment Terms Template', invoice.payment_terms_template, 'allocate_payment_based_on_payment_terms'):
        for term in terms:
            if term.outstanding:
                payment.append('references', dict(reference_row, payment_term=term.payment_term, allocated_amount=term.outstanding))
    else:
        payment.append('references', dict(reference_row, allocated_amount=outstanding))
    return payment
