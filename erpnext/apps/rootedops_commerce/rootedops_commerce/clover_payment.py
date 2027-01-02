"""Post one verified card capture into ERP clearing in one Frappe transaction.

The module keeps its name because installed workers call it. capture_processors.py decides which processors it accepts.
"""
import hmac
import json

import frappe

from rootedops_commerce.diagnostics import commerce_rpc

from rootedops_commerce.capture_processors import LEGACY, additional, receipt_identity
from rootedops_commerce.contract import mapping_key
from rootedops_commerce import live_order
from rootedops_commerce.external_receipt import canonical, finish, lock_receipt
from rootedops_commerce.order_service import _authorized, _attach_financial_documents, attach_financial_documents
from rootedops_commerce.tax_contract import _money

STAGING = {'erp-test.danks.store': 'shop-test.danks.store',
           'erp-test2.danks.store': 'shop-test2.danks.store'}


def verified_config(data, signature):
    routine = bool(data.get('routine_policy_id'))
    if routine:
        from rootedops_commerce.routine_order import policy_for
        policy_for(data['site_key'])
        live = frappe.local.site == live_order.ERP_SITE
    else:
        live = live_order.authorize(data, capture=True)
    processor = data.get('processor')
    if processor == LEGACY:
        config = frappe.conf.get('commerce_clover_capture_pilot') or {}
        environment, reference = 'production' if live else 'sandbox', 'clover_ecommerce_charge'
    else:
        config = additional(frappe.conf).get(processor) or {}
        environment, reference = config.get('environment'), config.get('reference_type')
        if not routine or environment != ('production' if live else 'sandbox'):
            raise ValueError('Another processor posts only reviewed routine captures of this environment')
    secret = config.get('evidence_hmac') or ''
    if (config.get('enabled') is not True or len(secret) < 32
            or not (live or routine) and STAGING.get(frappe.local.site) != data.get('site_key')
            or config.get('merchant_id') != data.get('merchant_id')
            or not config.get('merchant_id')):
        raise ValueError('Capture posting requires the matched processor settings')
    proof = hmac.digest(secret.encode(), canonical(data), 'sha256').hex()
    if not isinstance(signature, str) or not hmac.compare_digest(proof, signature):
        raise ValueError('Payment evidence is not authenticated')
    if (data.get('provider_environment') != environment
            or data.get('verification') != 'verified_adapter' or data.get('state') != 'captured'
            or data.get('processor_reference_type') != reference
            or data.get('provider') != 'woocommerce' or not data.get('payment_id')
            or _money(data.get('refunded_amount'))):
        raise ValueError('Only verified unrefunded captures may post')
    return config


@frappe.whitelist(methods=['POST'])
@commerce_rpc
def reconcile_capture(payload, signature):
    _authorized(financial=True)
    data = frappe.parse_json(payload)
    config = verified_config(data, signature)
    source = {key: data[key] for key in ('provider', 'site_key', 'external_order_id')}
    key = mapping_key(*source.values())
    routine = bool(data.get('routine_policy_id'))
    attach = _attach_financial_documents if routine else attach_financial_documents
    state = frappe.get_doc('Commerce Order State', key, for_update=True)
    state.check_permission('write')
    order = frappe.get_doc('Sales Order', state.sales_order, for_update=True)
    order.check_permission('read')
    amount = _money(data['captured_amount'])
    if (not amount or order.company != config['company'] or order.currency != data['currency']
            or _money(order.grand_total) != amount or order.docstatus not in ((0, 1) if routine else (1,))
            or state.status not in ('processing', 'completed')):
        raise ValueError('Active submitted sale, exact capture total and reviewed company required')
    clearing = frappe.get_doc('Account', config['clearing_account'])
    clearing.check_permission('read')
    if (clearing.company != order.company or clearing.account_currency != order.currency
            or clearing.is_group or clearing.disabled or clearing.root_type != 'Asset'
            or clearing.account_type not in ('Bank', 'Cash')):
        raise ValueError('Enabled company/currency clearing account required')
    if routine:
        from rootedops_commerce.routine_order import verify_capture
        verify_capture(data, state, order, config)
    basis = {k: v for k, v in data.items() if k not in ('source_revision', 'channel_quote_id')} if routine else data
    receipt = lock_receipt(*receipt_identity(data), basis)
    if receipt.result:
        prior = json.loads(receipt.result)
        if [prior['sales_invoice'], prior['payment_entry']] != [state.sales_invoice, state.payment_entry]:
            raise ValueError('ERP capture references require reconciliation')
        _verify_clearing(prior['payment_entry'], clearing.name, data)
        attach(dict(source, sales_invoice=state.sales_invoice, payment_entry=state.payment_entry))
        return prior
    if routine:
        from rootedops_commerce.routine_order import require_no_financial_effects
        require_no_financial_effects(state, order)
    if order.docstatus == 0:
        if state.sales_invoice or state.payment_entry:
            raise ValueError('Draft order has linked financial documents; review required')
        order.submit()
    if state.sales_invoice or state.payment_entry:
        if not state.sales_invoice or not state.payment_entry:
            raise ValueError('Partial pre-existing ERP links require reviewed reconciliation')
        invoice_name, payment_name = state.sales_invoice, state.payment_entry
        _verify_clearing(payment_name, clearing.name, data)
    else:
        from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice

        from rootedops_commerce.order_payment import receive_payment
        from rootedops_commerce.routine_order import align_invoice_dates
        invoice = make_sales_invoice(order.name)
        invoice.update_stock = 0
        # Verified routine captures are payable immediately on the signed posting day;
        # non-routine paths preserve legitimate future due dates / payment schedules
        # while still clamping local-clock defaults earlier than posting_date.
        align_invoice_dates(invoice, data['posting_date'], immediate_payment=bool(routine))
        invoice.insert()
        if _money(invoice.grand_total) != amount:
            raise ValueError('Native invoice total differs from verified capture')
        if routine:
            _verify_invoice_taxes(invoice, order)
        invoice.submit()
        payment = receive_payment(invoice, clearing.name, data['posting_date'], data['payment_id'])
        payment.insert()
        payment.submit()
        invoice_name, payment_name = invoice.name, payment.name
    attached = attach(dict(source, sales_invoice=invoice_name, payment_entry=payment_name))
    return finish(receipt, {key: attached[key] for key in ('sales_order', 'sales_invoice', 'payment_entry')})


def _verify_clearing(name, account, data):
    payment = frappe.get_doc('Payment Entry', name)
    payment.check_permission('read')
    if payment.paid_to != account or payment.reference_no != data['payment_id']:
        raise ValueError('ERP receipt processor identity or clearing account differs')



def _verify_invoice_taxes(invoice, order):
    def taxes(document):
        return sorted((row.charge_type, row.account_head, _money(row.tax_amount)) for row in document.taxes)

    if taxes(invoice) != taxes(order):
        raise ValueError('Native invoice tax liabilities differ from checkout evidence')

@frappe.whitelist(methods=['POST'])
@commerce_rpc
def read_routine_capture(payload, signature, allow_missing=False):
    """Read durable receipt and native documents independently of the write response."""
    import hashlib

    _authorized(financial=True)
    data = frappe.parse_json(payload)
    if not data.get('routine_policy_id'):
        raise ValueError('Routine capture evidence required')
    config = verified_config(data, signature)
    key = hashlib.sha256(canonical(list(receipt_identity(data)))).hexdigest()
    state = frappe.get_doc('Commerce Order State', mapping_key(data['provider'], data['site_key'], data['external_order_id']))
    state.check_permission('read')
    order = frappe.get_doc('Sales Order', state.sales_order)
    order.check_permission('read')
    from rootedops_commerce.routine_order import require_no_financial_effects, verify_capture
    verify_capture(data, state, order, config)
    if allow_missing is True and not frappe.db.exists('Commerce External Receipt', key):
        require_no_financial_effects(state, order)
        return {'status': 'not_posted'}
    receipt = frappe.get_doc('Commerce External Receipt', key)
    receipt.check_permission('read')
    basis = {k: v for k, v in data.items() if k not in ('source_revision', 'channel_quote_id')}
    if receipt.fingerprint != hashlib.sha256(canonical(basis)).hexdigest():
        raise ValueError('Routine capture receipt fingerprint differs')
    result = json.loads(receipt.result)
    if result != dict(sales_order=state.sales_order, sales_invoice=state.sales_invoice, payment_entry=state.payment_entry):
        raise ValueError('Routine capture native links differ')
    invoice = frappe.get_doc('Sales Invoice', state.sales_invoice)
    payment = frappe.get_doc('Payment Entry', state.payment_entry)
    for doc in (invoice, payment):
        doc.check_permission('read')
    if any(doc.docstatus != 1 for doc in (order, invoice, payment)):
        raise ValueError('Routine financial documents are not submitted')
    _verify_invoice_taxes(invoice, order)
    if (invoice.update_stock or invoice.is_return or invoice.currency != data['currency']
            or invoice.company != order.company or invoice.customer != order.customer
            or str(invoice.posting_date) != data['posting_date']
            or not invoice.items or any(line.sales_order != order.name for line in invoice.items)
            or _money(invoice.grand_total) != _money(data['captured_amount'])
            or payment.payment_type != 'Receive' or payment.paid_to != config['clearing_account']
            or payment.company != order.company or payment.party != order.customer
            or payment.reference_no != data['payment_id'] or len(payment.references) != 1
            or str(payment.posting_date) != data['posting_date']
            or payment.references[0].reference_doctype != 'Sales Invoice'
            or payment.references[0].reference_name != invoice.name
            or _money(payment.references[0].allocated_amount) != _money(data['captured_amount'])):
        raise ValueError('Routine financial destination differs from verified capture')
    return result
