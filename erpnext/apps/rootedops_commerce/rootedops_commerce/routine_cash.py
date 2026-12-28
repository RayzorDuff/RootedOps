"""Post an operator's recorded cash receipt for a routine WooCommerce order.

The Sales Order stays a draft until MushroomProcess holds the receipt of the full amount. WooCommerce
statuses, delivery and collection never count as payment here.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import uuid

import frappe

from rootedops_commerce.clover_payment import _verify_invoice_taxes
from rootedops_commerce.contract import mapping_key
from rootedops_commerce.diagnostics import commerce_rpc
from rootedops_commerce.external_receipt import canonical, finish, lock_receipt
from rootedops_commerce.order_service import _attach_financial_documents, _authorized
from rootedops_commerce.routine_order import (
    align_invoice_dates, cash_policy, checkout_for_state, policy_for, require_no_financial_effects,
)
from rootedops_commerce.tax_contract import _money

FIELDS = {'provider', 'site_key', 'external_order_id', 'processor', 'state', 'verification', 'receipt_id', 'amount',
          'currency', 'received_at', 'operator', 'sales_order', 'source_revision', 'routine_policy_id'}


def verified(payload, signature):
    """Authenticate the receipt and return it with its policies and the UTC day the cash was received."""
    data = frappe.parse_json(payload)
    secret = (frappe.conf.get('commerce_cash_accounting') or {}).get('evidence_hmac')
    if not isinstance(secret, str) or len(secret) < 32:
        raise ValueError('ERP cash evidence key is unavailable')
    proof = hmac.digest(secret.encode(), canonical(data), 'sha256').hex()
    if not isinstance(signature, str) or not hmac.compare_digest(proof, signature):
        raise ValueError('Cash receipt evidence is not authenticated')
    policy = policy_for(data['site_key'])
    cash = cash_policy(policy)
    operator = str(data.get('operator') or '').strip()
    if (set(data) != FIELDS or data['provider'] != 'woocommerce' or data['processor'] != 'cash'
            or data['state'] != 'received' or data['verification'] != 'mp_operator_receipt'
            or not operator or operator == 'system' or data['currency'] != 'USD' or _money(data['amount']) <= 0
            or data['routine_policy_id'] != policy['policy_id'] or str(uuid.UUID(data['receipt_id'])) != data['receipt_id']):
        raise ValueError('Exact operator cash receipt required')
    received = datetime.fromisoformat(data['received_at'].replace('Z', '+00:00'))
    if received.tzinfo is None or received > datetime.now(timezone.utc) + timedelta(minutes=5):
        raise ValueError('Cash receipt time is invalid')
    return data, policy, cash, received.astimezone(timezone.utc).date().isoformat()


def _scope(data, policy, state, order, received_day):
    """The staged unpaid order that this receipt pays, checked again. Returns the posting day."""
    from erpnext.accounts.utils import get_fiscal_year

    # Payment can follow days later. A retained earlier policy still proves the order it admitted.
    evidence = checkout_for_state(state, order, shipment=True)
    day = max(str(order.transaction_date), received_day)
    if (state.status not in ('processing', 'completed') or state.revision != data['source_revision']
            or order.name != data['sales_order'] or order.docstatus not in (0, 1) or order.currency != data['currency']
            or order.company != policy['company'] or order.selling_price_list != policy['selling_price_list']
            or _money(order.grand_total) != _money(data['amount'])
            or evidence['payment_reference'] is not None or evidence['paid_at_gmt'] is not None
            or evidence['prepayment']['proof'].get('tender') != 'cash'
            or evidence['revision'] != state.revision or _money(evidence['calculated_total']) != _money(data['amount'])
            or not policy['valid_from'] <= day <= (day if policy['valid_through'] is None else policy['valid_through'])):
        raise ValueError('Cash receipt differs from the staged order')
    get_fiscal_year(day, company=order.company)
    return day


def _account(cash, order):
    account = frappe.get_doc('Account', cash['cash_account'])
    account.check_permission('read')
    if (account.company != order.company or account.account_currency != order.currency or account.is_group
            or account.disabled or account.root_type != 'Asset' or account.account_type not in ('Cash', 'Bank')):
        raise ValueError('Reviewed enabled cash account required')
    return account.name


def _basis(data):
    # A later WooCommerce revision or a renewed policy must find the same receipt.
    return {key: value for key, value in data.items() if key not in ('source_revision', 'routine_policy_id')}


def _documents(data, state, order, account, day):
    """Read the native documents again. Nothing is trusted from the write response."""
    invoice = frappe.get_doc('Sales Invoice', state.sales_invoice)
    payment = frappe.get_doc('Payment Entry', state.payment_entry)
    for doc in (invoice, payment):
        doc.check_permission('read')
    if any(doc.docstatus != 1 for doc in (order, invoice, payment)):
        raise ValueError('Cash financial documents are not submitted')
    _verify_invoice_taxes(invoice, order)
    if (invoice.update_stock or invoice.is_return or invoice.currency != data['currency']
            or invoice.company != order.company or invoice.customer != order.customer
            or str(invoice.posting_date) != day or str(payment.posting_date) != day
            or not invoice.items or any(line.sales_order != order.name for line in invoice.items)
            or _money(invoice.grand_total) != _money(data['amount'])
            or payment.payment_type != 'Receive' or payment.paid_to != account
            or payment.company != order.company or payment.party != order.customer
            or payment.reference_no != 'mp-cash:' + data['receipt_id']
            or _money(payment.received_amount) != _money(data['amount']) or len(payment.references) != 1
            or payment.references[0].reference_doctype != 'Sales Invoice'
            or payment.references[0].reference_name != invoice.name
            or _money(payment.references[0].allocated_amount) != _money(data['amount'])):
        raise ValueError('Cash financial documents differ from the receipt')
    return dict(sales_order=order.name, sales_invoice=invoice.name, payment_entry=payment.name)


@frappe.whitelist(methods=['POST'])
@commerce_rpc
def post_receipt(payload, signature):
    """Submit the order and post its invoice and payment in one transaction."""
    _authorized(financial=True)
    data, policy, cash, received_day = verified(payload, signature)
    state = frappe.get_doc('Commerce Order State',
                           mapping_key(data['provider'], data['site_key'], data['external_order_id']), for_update=True)
    state.check_permission('write')
    order = frappe.get_doc('Sales Order', state.sales_order, for_update=True)
    order.check_permission('read')
    day = _scope(data, policy, state, order, received_day)
    account = _account(cash, order)
    receipt = lock_receipt('routine_cash', [data['provider'], data['site_key'], data['receipt_id']], _basis(data))
    if receipt.result:
        prior = json.loads(receipt.result)
        if prior != _documents(data, state, order, account, day):
            raise ValueError('ERP cash references require reconciliation')
        return prior
    require_no_financial_effects(state, order)
    if order.docstatus == 0:
        order.submit()
    from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
    from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice

    invoice = make_sales_invoice(order.name)
    # Older ERPNext 16 releases turn permission checks off here and newer ones do not. An identity without the
    # reviewed grants must not work until the next ERPNext upgrade and then fail.
    invoice.flags.ignore_permissions = False
    invoice.update_stock = 0
    align_invoice_dates(invoice, day, immediate_payment=True)
    invoice.insert()
    if _money(invoice.grand_total) != _money(data['amount']):
        raise ValueError('Native invoice total differs from the cash receipt')
    _verify_invoice_taxes(invoice, order)
    invoice.submit()
    payment = get_payment_entry('Sales Invoice', invoice.name, bank_account=account)
    payment.posting_date = payment.reference_date = day
    payment.reference_no = 'mp-cash:' + data['receipt_id']
    payment.paid_to = account
    if cash.get('mode_of_payment'):
        payment.mode_of_payment = cash['mode_of_payment']
    payment.insert()
    payment.submit()
    attached = _attach_financial_documents({key: data[key] for key in ('provider', 'site_key', 'external_order_id')}
                                           | dict(sales_invoice=invoice.name, payment_entry=payment.name))
    return finish(receipt, {key: attached[key] for key in ('sales_order', 'sales_invoice', 'payment_entry')})


@frappe.whitelist(methods=['POST'])
@commerce_rpc
def read_receipt(payload, signature, allow_missing=False):
    """Read the durable receipt and its native documents independently of the write response."""
    _authorized(financial=True)
    data, policy, cash, received_day = verified(payload, signature)
    state = frappe.get_doc('Commerce Order State',
                           mapping_key(data['provider'], data['site_key'], data['external_order_id']))
    state.check_permission('read')
    order = frappe.get_doc('Sales Order', state.sales_order)
    order.check_permission('read')
    day = _scope(data, policy, state, order, received_day)
    key = hashlib.sha256(canonical(['routine_cash', [data['provider'], data['site_key'], data['receipt_id']]])).hexdigest()
    if allow_missing is True and not frappe.db.exists('Commerce External Receipt', key):
        require_no_financial_effects(state, order)
        return {'status': 'not_posted'}
    receipt = frappe.get_doc('Commerce External Receipt', key)
    receipt.check_permission('read')
    if receipt.fingerprint != hashlib.sha256(canonical(_basis(data))).hexdigest():
        raise ValueError('Cash receipt fingerprint differs')
    result = _documents(data, state, order, _account(cash, order), day)
    if json.loads(receipt.result) != result:
        raise ValueError('Cash receipt native links differ')
    return result
