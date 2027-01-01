"""Attach reviewed stock-neutral accounting evidence for a free Woo order."""
from collections import Counter
from decimal import Decimal
import hashlib
import re

import frappe

from rootedops_commerce.diagnostics import commerce_rpc

from rootedops_commerce import live_order
from rootedops_commerce.contract import mapping_key
from rootedops_commerce.external_receipt import canonical, finish, lock_receipt


def reviewed_zero_balance(event):
    if (event.get('order_intake_mode') != 'reviewed_mapping'
            or event.get('provider') != 'woocommerce'
            or event.get('payment_processor') != 'no_payment_required'
            or event.get('processor_payment_id') is not None
            or event.get('refunds') != []
            or event.get('status') not in ('processing', 'completed', 'cancelled')
            or Decimal(event['total']) != 0):
        raise ValueError('Reviewed Woo zero-balance snapshot required')
    digest = event.get('commercial_sha256', '')
    if not re.fullmatch('[0-9a-f]{64}', digest):
        raise ValueError('Reviewed commercial digest required')
    approval = live_order.authorize(event, return_approval=True)
    if approval:
        review = approval.get('zero_balance')
    else:
        staging_sites = {'erp-test.danks.store': 'shop-test.danks.store',
                         'erp-test2.danks.store': 'shop-test2.danks.store'}
        review = ((frappe.conf.get('commerce_zero_balance_fixture') or {}).get(event['external_order_id'])
                  if staging_sites.get(frappe.local.site) == event['site_key'] else None)
    if (not isinstance(review, dict) or review.get('commercial_sha256') != digest
            or review.get('treatment') not in ('owner_distribution', 'promotional_expense')
            or not str(review.get('review_reference') or '').strip()):
        raise ValueError('ERP approval requires the reviewed digest, accounting treatment and review reference')
    return review


def record_staged_digest(source_key, digest):
    evidence = {'commercial_sha256': digest}
    receipt = lock_receipt('woo_zero_balance_staged', source_key, evidence)
    if not receipt.result:
        finish(receipt, evidence)


def validate_invoice(order, invoice):
    if (order.docstatus != 1 or invoice.docstatus != 1
            or invoice.is_return or invoice.is_pos or invoice.update_stock
            or Decimal(str(order.grand_total)) != 0 or Decimal(str(invoice.grand_total)) != 0
            or Decimal(str(invoice.outstanding_amount)) != 0
            or (invoice.company, invoice.customer, invoice.currency)
            != (order.company, order.customer, order.currency)):
        raise ValueError('Submitted zero-balance stock-neutral order and invoice required')
    expected = {row.name: row for row in order.items}
    quantities = Counter()
    for row in invoice.items:
        source = expected.get(row.so_detail)
        qty = Decimal(str(row.qty))
        if (row.sales_order != order.name or not source or row.item_code != source.item_code
                or row.uom != source.uom or row.conversion_factor != source.conversion_factor
                or Decimal(str(row.price_list_rate)) != Decimal(str(source.price_list_rate))
                or Decimal(str(row.discount_amount)) != Decimal(str(source.discount_amount))
                or row.is_free_item or qty <= 0 or Decimal(str(row.amount)) != 0 or Decimal(str(row.net_amount)) != 0):
            raise ValueError('Invoice item does not match the zero-balance order')
        quantities[row.so_detail] += qty
    if not expected or quantities != {name: Decimal(str(row.qty)) for name, row in expected.items()}:
        raise ValueError('Zero-balance invoice must account for every order unit')


@frappe.whitelist(methods=['POST'])
@commerce_rpc
def attach(payload):
    from rootedops_commerce.order_service import _authorized

    _authorized(financial=True)
    event = frappe.parse_json(payload)
    routine = bool(event.get('routine_policy_id'))
    review = None if routine else reviewed_zero_balance(event)
    key = mapping_key(event['provider'], event['site_key'], event['external_order_id'])
    state = frappe.get_doc('Commerce Order State', key, for_update=True)
    state.check_permission('write')
    if (state.status not in ('processing', 'completed') or state.status != event['status']
            or state.revision != event['revision'] or state.payment_entry):
        raise ValueError('Current active order and absence of payment required')
    staged_key = hashlib.sha256(canonical(['woo_zero_balance_staged', key])).hexdigest()
    staged = frappe.get_doc('Commerce External Receipt', staged_key)
    staged.check_permission('read')
    if frappe.parse_json(staged.result) != {'commercial_sha256': event['commercial_sha256']}:
        raise ValueError('ERP staged order differs from the reviewed Woo snapshot')
    order = frappe.get_doc('Sales Order', state.sales_order, for_update=True)
    order.check_permission('read')
    if routine:
        review = _routine_review(event, state, order)
        invoice_name = state.sales_invoice
        if not invoice_name:
            from rootedops_commerce.routine_order import require_no_financial_effects
            require_no_financial_effects(state, order)
            if order.docstatus == 0:
                order.submit()
            from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice
            from rootedops_commerce.routine_order import align_invoice_dates
            invoice = make_sales_invoice(order.name)
            invoice.update_stock = 0
            align_invoice_dates(invoice, order.transaction_date, immediate_payment=False)
            invoice.insert()
            invoice.submit()
            invoice_name = invoice.name
    else:
        invoice_name = review.get('sales_invoice')
        if not invoice_name or state.sales_invoice and state.sales_invoice != invoice_name:
            raise ValueError('Select the reviewed submitted Sales Invoice in ERP approval')
    invoice = frappe.get_doc('Sales Invoice', invoice_name, for_update=True)
    invoice.check_permission('read')
    validate_invoice(order, invoice)
    packet = dict(classification='verified_no_payment_required', sales_order=order.name,
                  sales_invoice=invoice.name, commercial_sha256=event['commercial_sha256'],
                  treatment=review['treatment'], review_reference=review['review_reference'])
    for audit_key in ('decision_id', 'policy_id', 'actor'):
        if audit_key in review:
            packet[audit_key] = review[audit_key]
    receipt = lock_receipt('woo_zero_balance', key, packet)
    if receipt.result:
        return frappe.parse_json(receipt.result)
    # Same unique invoice namespace as the positive-payment attachment.
    from rootedops_commerce.order_service import link_financial_document
    link_financial_document(key, 'Sales Invoice', invoice.name)
    state.sales_invoice = invoice.name
    state.save()
    return finish(receipt, dict(packet, erp_receipt=receipt.name))



def _routine_review(event, state, order):
    from erpnext.accounts.utils import get_fiscal_year
    from rootedops_commerce.routine_order import (
        checkout_for_state, policy_for, verify_guided_decision, zero_checkout_review,
    )

    policy = policy_for(event['site_key'])
    quote = checkout_for_state(state, order)
    if (event['routine_policy_id'] != policy['policy_id']
            or state.revision != event['revision'] or state.status != event['status']
            or state.status not in ('processing', 'completed') or state.payment_entry
            or event['refunds'] != [] or event['channel_tax_evidence'] != quote
            or quote['policy_id'] != policy['tax_policy_id']
            or order.company != policy['company'] or order.selling_price_list != policy['selling_price_list']
            or order.docstatus not in (0, 1) or order.currency != 'USD' or order.grand_total != 0
            or not policy['valid_from'] <= str(order.transaction_date) <= (str(order.transaction_date)
                    if policy['valid_through'] is None else policy['valid_through'])):
        raise ValueError('Routine zero checkout is outside the reviewed ERP scope')
    get_fiscal_year(order.transaction_date, company=order.company)
    if event.get('operator_decision') is not None:
        review = verify_guided_decision(
            event, quote, policy, event['operator_decision'], day=str(order.transaction_date),
        )
        if review['treatment'] not in ('owner_distribution', 'promotional_expense'):
            raise ValueError('Zero-balance guided decision requires owner or promotional treatment')
        return review
    return zero_checkout_review(event, quote, policy)


@frappe.whitelist(methods=['POST'])
@commerce_rpc
def read_routine_zero_balance(payload, allow_missing=False):
    from rootedops_commerce.order_service import _authorized

    _authorized(financial=True)
    event = frappe.parse_json(payload)
    key = mapping_key(event['provider'], event['site_key'], event['external_order_id'])
    state = frappe.get_doc('Commerce Order State', key)
    state.check_permission('read')
    order = frappe.get_doc('Sales Order', state.sales_order)
    order.check_permission('read')
    review = _routine_review(event, state, order)
    receipt_key = hashlib.sha256(canonical(['woo_zero_balance', key])).hexdigest()
    if allow_missing is True and not frappe.db.exists('Commerce External Receipt', receipt_key):
        from rootedops_commerce.routine_order import require_no_financial_effects
        require_no_financial_effects(state, order)
        return {'status': 'not_posted'}
    receipt = frappe.get_doc('Commerce External Receipt', receipt_key)
    receipt.check_permission('read')
    invoice = frappe.get_doc('Sales Invoice', state.sales_invoice)
    invoice.check_permission('read')
    validate_invoice(order, invoice)
    expected = dict(classification='verified_no_payment_required', sales_order=order.name,
                    sales_invoice=invoice.name, commercial_sha256=event['commercial_sha256'], **review)
    if (str(invoice.posting_date) != str(order.transaction_date)
            or receipt.fingerprint != hashlib.sha256(canonical(expected)).hexdigest()
            or frappe.parse_json(receipt.result) != dict(expected, erp_receipt=receipt_key)):
        raise ValueError('Routine zero-balance evidence differs from the native documents')
    return frappe.parse_json(receipt.result)


def attached(state):
    key = hashlib.sha256(canonical(['woo_zero_balance', state.name])).hexdigest()
    if not frappe.db.exists('Commerce External Receipt', key):
        return False
    receipt = frappe.get_doc('Commerce External Receipt', key)
    receipt.check_permission('read')
    packet = frappe.parse_json(receipt.result)
    return (packet.get('classification') == 'verified_no_payment_required'
            and packet['sales_order'] == state.sales_order
            and packet['sales_invoice'] == state.sales_invoice)
