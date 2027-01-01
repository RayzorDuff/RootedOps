"""ERP-side boundary for explicitly enabled routine order admission."""
from datetime import date, datetime
import hashlib
import hmac
import json
import re

import frappe

from rootedops_commerce import live_order
from rootedops_commerce.capture_processors import admitted, policy_account
from rootedops_commerce.external_receipt import canonical
from rootedops_commerce.tax_contract import _money

ISO_DAY = re.compile(r'^\d{4}-\d{2}-\d{2}$')


class CommerceAdmissionLimitError(ValueError):
    """The signed Clover checkout exceeds the current routine ERP ceiling."""


def _parse_iso_day(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()[:10]
    if ISO_DAY.match(text):
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    return None


def align_invoice_dates(invoice, posting_date, *, immediate_payment=False):
    """Set posting_date and prevent ERPNext 'Due Date cannot be before Posting Date'.

    - When immediate_payment=True (verified immediately paid routine Clover orders),
      due_date and payment_schedule dates are aligned directly to posting_date.
    - When immediate_payment=False (non-routine Clover, cash, zero-balance, and
      historical credit-note paths), legitimate credit terms and historical payment
      schedules on or after posting_date are preserved; only dates strictly earlier
      than posting_date (e.g., local-clock defaults behind UTC posting_date) are clamped.
    """
    day = str(posting_date)
    posting_day = _parse_iso_day(day)
    invoice.posting_date = day
    invoice.set_posting_time = 1
    if immediate_payment:
        invoice.due_date = day
        for term in invoice.get('payment_schedule') or []:
            term.due_date = day
        return invoice

    due_day = _parse_iso_day(getattr(invoice, 'due_date', None))
    if posting_day is not None and due_day is not None and due_day < posting_day:
        invoice.due_date = day
    for term in invoice.get('payment_schedule') or []:
        term_day = _parse_iso_day(getattr(term, 'due_date', None))
        if posting_day is not None and term_day is not None and term_day < posting_day:
            term.due_date = day
    return invoice


def _valid_window(policy):
    # valid_through must be stated. An explicit null means in force until revoked or superseded.
    start = policy.get('valid_from')
    end = policy.get('valid_through', '')
    if end is None:
        end = start
    if not (isinstance(start, str) and isinstance(end, str)
            and ISO_DAY.match(start) and ISO_DAY.match(end)):
        return False
    try:
        return date.fromisoformat(start) <= date.fromisoformat(end)
    except ValueError:
        return False


def require_no_financial_effects(state, order):
    # A legitimate cancelled invoice can coexist with a fresh reconciliation.
    # An active invoice linked directly by native Sales Order Item is ambiguous
    # even when the integration state has no invoice link.
    existing_invoice = frappe.db.sql(
        """SELECT 1 FROM `tabSales Invoice Item` item
        JOIN `tabSales Invoice` invoice ON invoice.name=item.parent
        WHERE item.sales_order=%s AND item.parenttype='Sales Invoice'
            AND invoice.docstatus IN (0, 1) LIMIT 1""", (order.name,))
    if state.sales_invoice or state.payment_entry or existing_invoice:
        raise ValueError('Pre-existing financial effects require explicit reconciliation')


def policy_for(site_key, *, shipment_receipt_policy_id=None):
    raw_policy = frappe.conf.get('commerce_routine_order')
    if raw_policy is None and frappe.conf.get('commerce_routine_order_policy') is not None:
        raise ValueError("Misnamed ERPNext site_config key 'commerce_routine_order_policy'; configure 'commerce_routine_order'")
    policy = raw_policy if isinstance(raw_policy, dict) else {}
    if shipment_receipt_policy_id and shipment_receipt_policy_id != policy.get('policy_id'):
        raw_history = frappe.conf.get('commerce_routine_order_history')
        history = raw_history if isinstance(raw_history, dict) else {}
        hist_entry = history.get(shipment_receipt_policy_id)
        policy = hist_entry if isinstance(hist_entry, dict) else {}
        if policy.get('policy_id') != shipment_receipt_policy_id:
            raise ValueError('Retained routine shipment policy is unavailable')
    if (policy.get('version') != 1 or policy.get('enabled') is not True
            or not policy.get('policy_id') or policy.get('site_key') != site_key
            or policy.get('erp_site') != frappe.local.site):
        raise ValueError('Reviewed routine financial policy is required')
    if not _valid_window(policy):
        raise ValueError('Routine financial policy requires valid ISO valid_from and valid_through dates')
    if frappe.local.site == live_order.ERP_SITE and site_key != live_order.WOO_SITE:
        raise ValueError('Routine Woo site differs from the production tenant')
    return policy


def verify_guided_decision(event, quote, policy, operator_decision, *, day=None, signing_key=None):
    """Independently verify a signed operator decision against ERPNext policy."""
    secret = signing_key if signing_key is not None else (frappe.conf.get('commerce_channel_tax_evidence_key') or '')
    if not isinstance(secret, str) or len(secret) < 32:
        raise ValueError('ERP operator decision signing key is unavailable')
    if (not isinstance(operator_decision, dict)
            or not isinstance(operator_decision.get('decision'), dict)
            or not isinstance(operator_decision.get('signature'), str)):
        raise ValueError('Signed guided operator decision envelope required')
    dec = operator_decision['decision']
    encoded = json.dumps(dec, sort_keys=True, separators=(',', ':')).encode()
    expected = hmac.digest(secret.encode(), encoded, 'sha256').hex()
    if not hmac.compare_digest(expected, operator_decision['signature']):
        raise ValueError('Invalid guided operator decision signature')
    actor = str(dec.get('actor') or '').strip().lower()
    reason = str(dec.get('reason') or '').strip()
    decision_id = str(dec.get('decision_id') or '').strip()
    if (dec.get('version') != 1 or not decision_id or not actor or actor == 'system' or not reason
            or dec.get('provider') != event.get('provider')
            or dec.get('site_key') != event.get('site_key')
            or str(dec.get('external_order_id')) != str(event.get('external_order_id'))
            or int(dec.get('revision', -1)) != int(event['revision'])
            or dec.get('event_id') != event.get('event_id')):
        raise ValueError('Guided operator decision does not match this exact order revision')
    effective_day = day or str(event.get('commercial', {}).get('order_date') or '')
    guided = policy.get('guided_decisions') or {}
    treatment = dec.get('treatment')

    if treatment in ('owner_distribution', 'promotional_expense'):
        section = guided.get(treatment) or {}
        merchandise = [row for row in quote['lines'] if row['kind'] == 'merchandise']
        discount = sum(_money(row['subtotal']) - _money(row['line_total']) for row in merchandise)
        codes = [str(c).strip().lower() for c in (quote.get('promotion_codes') or [])]
        allowed_coupons = {str(c).strip().lower() for c in (section.get('coupon_codes') or []) if str(c).strip()}
        if (section.get('enabled') is not True
                or section.get('version') != int(dec.get('policy_version', 0))
                or section.get('policy_id') != dec.get('policy_id')
                or not str(section.get('review_reference') or '').strip()
                or not (section['valid_from'] <= effective_day <= (effective_day if section['valid_through'] is None else section['valid_through']))
                or event.get('payment_processor') != 'no_payment_required'
                or event.get('processor_payment_id') is not None or quote.get('payment_reference') is not None
                or event.get('refunds') != []
                or not event.get('commercial_sha256')
                or dec.get('commercial_sha256') != event['commercial_sha256']
                or quote.get('promotion_digest') != event['commercial_sha256']
                or _money(event['total']) or _money(quote['tax_total']) or quote['components']
                or any(_money(row['line_total']) or _money(row['tax']) for row in quote['lines'])
                or not merchandise
                or not (0 < discount <= _money(section['max_discount']))
                or (section.get('items') and ({row['item_code'] for row in merchandise} - set(section['items'])))
                or (not codes or not allowed_coupons or set(codes) - allowed_coupons)
                or (section.get('shipping_methods') and quote.get('shipping_method') not in section['shipping_methods'])):
            raise ValueError('Order is outside the reviewed guided zero-balance policy')
        return {
            'treatment': treatment,
            'review_reference': section['review_reference'],
            'decision_id': decision_id,
            'policy_id': section['policy_id'],
            'actor': actor,
        }

    if treatment == 'shipping_policy_exception':
        section = guided.get('shipping_discrepancy') or {}
        shipping_lines = [row for row in quote['lines'] if row['kind'] == 'shipping']
        shipping_total = _money(event['commercial']['shipping'])
        if (section.get('enabled') is not True
                or section.get('version') != int(dec.get('policy_version', 0))
                or section.get('policy_id') != dec.get('policy_id')
                or not str(section.get('review_reference') or '').strip()
                or not (section['valid_from'] <= effective_day <= (effective_day if section['valid_through'] is None else section['valid_through']))
                or event.get('refunds') != []
                or quote.get('shipping_method') not in (section.get('allowed_shipping_methods') or [])
                or shipping_total > _money(section['max_shipping_variance'])
                or any(_money(row['tax']) for row in shipping_lines)):
            raise ValueError('Order is outside the reviewed discretionary shipping policy')
        return {
            'treatment': 'shipping_policy_exception',
            'review_reference': section['review_reference'],
            'decision_id': decision_id,
            'policy_id': section['policy_id'],
            'actor': actor,
            'shipping_method': quote.get('shipping_method'),
        }

    raise ValueError('Unsupported guided operator decision treatment')


def cash_policy(policy):
    """The reviewed cash block of the routine policy. Without it no cash order is staged or posted."""
    cash = policy.get('cash') or {}
    if (cash.get('enabled') is not True or policy.get('gift_only') is True or not cash.get('review_reference')
            or not cash.get('cash_account') or _money(cash.get('max_order_total')) <= 0):
        raise ValueError('Reviewed routine cash policy is required')
    return cash


def cash_scope(event, quote, policy):
    """A cash order is staged unpaid. Any sign of another payment refuses it."""
    cash = cash_policy(policy)
    if (event.get('processor_payment_id') is not None or quote.get('payment_reference') is not None
            or quote.get('paid_at_gmt') is not None or _money(event['total']) <= 0
            or ((quote.get('prepayment') or {}).get('proof') or {}).get('tender') != 'cash'):
        raise ValueError('Order lacks routine cash checkout evidence')
    if _money(event['total']) > _money(cash['max_order_total']):
        raise CommerceAdmissionLimitError('Cash order exceeds the approved automatic admission limit')


def stage_scope(event, values, *, operator_decision=None):
    policy = policy_for(event['site_key'])
    quote = event['tax_quote']
    day = values['transaction_date']
    zero = event.get('payment_processor') == 'no_payment_required'
    if zero:
        if operator_decision is not None:
            review = verify_guided_decision(event, quote, policy, operator_decision, day=day)
            if review['treatment'] not in ('owner_distribution', 'promotional_expense'):
                raise ValueError('Zero-balance guided decision requires owner or promotional treatment')
        else:
            zero_checkout_review(event, quote, policy)
    elif event.get('payment_processor') == 'cash':
        if operator_decision is not None:
            raise ValueError('Cash orders have no guided operator decision')
        cash_scope(event, quote, policy)
    elif (policy.get('gift_only') is True or not admitted(event.get('payment_processor'), policy) or not event.get('processor_payment_id')
          or _money(event['total']) <= 0
          or datetime.fromisoformat(quote['paid_at_gmt']).date().isoformat() != day):
        raise ValueError('Order lacks routine paid checkout evidence')
    elif operator_decision is not None:
        review = verify_guided_decision(event, quote, policy, operator_decision, day=day)
        if review['treatment'] != 'shipping_policy_exception':
            raise ValueError('Paid order guided decision only supports reviewed shipping exceptions')
    if (event.get('provider') != 'woocommerce' or event.get('order_intake_mode') != 'reviewed_mapping'
            or event.get('status') not in ('processing', 'completed') or event.get('refunds') != []
            or values['company'] != policy['company'] or values['selling_price_list'] != policy['selling_price_list']
            or quote.get('policy_id') != policy['tax_policy_id']
            or policy.get('posting_date_basis') != 'same_utc_checkout_and_paid_day'
            or not policy['valid_from'] <= day <= (day if policy['valid_through'] is None else policy['valid_through'])
            or datetime.fromisoformat(event['source_created_gmt']).date().isoformat() != day):
        raise ValueError('Order is outside routine financial scope')
    if event.get('external_customer_id') is None and values.get('customer') != policy['guest_customer']:
        raise ValueError('Routine guest Customer differs from approved policy')
    if not zero and _money(event['total']) > _money(policy['max_order_total']):
        raise CommerceAdmissionLimitError('Checkout exceeds the approved automatic admission limit')
    return policy


def zero_checkout_review(event, quote, policy):
    if policy.get('gift_only') is not True:
        return promotion_review(event, quote, policy)

    gift = policy.get('owner_distribution') or {}
    merchandise = [row for row in quote['lines'] if row['kind'] == 'merchandise']
    discount = sum(_money(row['subtotal']) - _money(row['line_total']) for row in merchandise)
    if (not gift.get('review_reference') or not gift.get('coupon_code')
            or quote.get('promotion_codes') != [gift['coupon_code']]
            or event.get('payment_processor') != 'no_payment_required'
            or event.get('processor_payment_id') is not None or quote.get('payment_reference') is not None
            or not event.get('commercial_sha256') or quote.get('promotion_digest') != event['commercial_sha256']
            or _money(event['total']) or _money(quote['tax_total']) or quote['components']
            or any(_money(row['line_total']) or _money(row['tax']) for row in quote['lines'])
            or not merchandise or {row['item_code'] for row in merchandise} - set(gift['items'])
            or not 0 < discount <= _money(gift['max_discount'])
            or not gift.get('destinations', {}).get(quote.get('address_ref'))
            or gift['destinations'][quote['address_ref']] != quote.get('jurisdiction_evidence')):
        raise ValueError('Zero checkout requires reviewed owner-distribution policy')
    return dict(treatment='owner_distribution', review_reference=gift['review_reference'])


def promotion_review(event, quote, policy):
    promo = policy.get('zero_promotion') or {}
    codes = quote.get('promotion_codes') or []
    merchandise = [row for row in quote['lines'] if row['kind'] == 'merchandise']
    discount = sum(_money(row['subtotal']) - _money(row['line_total']) for row in merchandise)
    if (promo.get('enabled') is not True or not promo.get('review_reference')
            or event.get('payment_processor') != 'no_payment_required'
            or event.get('processor_payment_id') is not None or quote.get('payment_reference') is not None
            or _money(event['total']) or not codes or set(codes) - set(promo['coupon_codes'])
            or not merchandise or {row['item_code'] for row in merchandise} - set(promo['items'])
            or not 0 < discount <= _money(promo['max_discount'])
            or not event.get('commercial_sha256') or quote.get('promotion_digest') != event['commercial_sha256']):
        raise ValueError('Zero checkout requires reviewed promotional policy')
    return dict(treatment='promotional_expense', review_reference=promo['review_reference'])


def checkout_identity(state):
    return hashlib.sha256(canonical(['channel_tax', [state.name, state.revision]])).hexdigest()


def checkout_for_state(state, order, *, shipment=False):
    receipt = frappe.get_doc('Commerce External Receipt', checkout_identity(state))
    receipt.check_permission('read')
    prior = json.loads(receipt.result)
    policy = policy_for(
        state.site_key,
        shipment_receipt_policy_id=prior.get('routine_policy_id') if shipment else None,
    )
    quote = prior.get('checkout')
    if (prior.get('sales_order') != order.name or prior.get('routine_policy_id') != policy['policy_id']
            or not isinstance(quote, dict) or quote.get('policy_id') != policy['tax_policy_id']
            or (shipment and order.company != policy['company'])):
        raise ValueError('Checkout evidence does not belong to the ERP order')
    return quote


def verify_capture(data, state, order, capture_config):
    policy = policy_for(data['site_key'])
    merchant, clearing = policy_account(data['processor'], policy)
    if (policy.get('gift_only') is True or data['routine_policy_id'] != policy['policy_id']
            or state.revision != data['source_revision']
            or capture_config.get('merchant_id') != merchant
            or capture_config.get('clearing_account') != clearing
            or capture_config.get('company') != policy['company']
            or order.company != policy['company'] or order.selling_price_list != policy['selling_price_list']
            or order.docstatus not in (0, 1) or order.currency != 'USD' or order.grand_total <= 0
            or not policy['valid_from'] <= data['posting_date'] <= (data['posting_date'] if policy['valid_through'] is None
                                                               else policy['valid_through'])):
        raise ValueError('Routine capture scope differs from the reviewed ERP state')
    evidence = checkout_for_state(state, order)
    if (evidence['payment_reference'] != data['payment_id']
            or evidence['quote_id'] != data['channel_quote_id'] or evidence['policy_id'] != policy['tax_policy_id']
            or evidence['revision'] != state.revision or _money(evidence['calculated_total']) != _money(data['captured_amount'])
            or data['posting_date'] != str(order.transaction_date)
            or datetime.fromisoformat(evidence['paid_at_gmt']).date().isoformat() != data['posting_date']):
        raise ValueError('Routine capture differs from the durable checkout receipt')
    from erpnext.accounts.utils import get_fiscal_year
    get_fiscal_year(data['posting_date'], company=order.company)


def allow_shipment(state, order):
    if (state.status not in ('processing', 'completed')
            or not frappe.db.exists('Commerce External Receipt', checkout_identity(state))):
        return False
    try:
        checkout_for_state(state, order, shipment=True)
    except ValueError:
        return False
    return True
