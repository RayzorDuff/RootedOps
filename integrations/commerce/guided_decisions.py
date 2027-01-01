"""Typed admission blockers, server-side delegated authorization, and guided decisions.

Fail-closed policy evaluation shared by the restricted operator API and the
background admission worker. Never invents accounting or tax policies, never
bypasses contradictory payment/tax/refund/inventory/identity evidence, and
never exposes raw receipts, customer PII, or credentials.
"""
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import json
import re

from destination_jurisdiction import address_identity
from nexus_monitor import US_DESTINATIONS
from orders import TAX_REVIEW_ACTIONS

DECISION_REVIEW_CODES = frozenset({
    'owner_distribution_decision_required',
    'promotional_distribution_decision_required',
    'shipping_discrepancy_decision_required',
    'zero_balance_policy_review',
    'operator_escalated_review',
})

OPERATIONAL_LABELS = {
    'processing': 'Processing',
    'decision_required': 'Decision required',
    'ready_for_fulfillment': 'Ready for fulfillment',
    'automatic_retry_pending': 'Automatic retry pending',
    'administrator_review_required': 'Administrator review required',
}

# Errors that must NEVER be bypassed by an operator approval button.
HARD_STOP_ERRORS = frozenset({
    'gateway_review',
    'cash_tender_review',
    'routine_financial_review',
    'routine_exception_review',
    'tax_review',
    'tax_classification_review',
    'tax_rate_review',
    'tax_checkout_mismatch_review',
    'destination_jurisdiction_review',
    'tax_delivery_fee_review',
    'tax_policy_expired_review',
    'tax_evidence_unavailable',
    'channel_tax_review',
    'channel_tax_configuration_review',
    'tax_shipping_policy_review',
    'item_unmapped',
    'item_disabled',
    'item_mapping_review',
    'inventory_review',
    'revision_conflict',
    'commercial_review',
    'order_status_review',
    'order_payload_review',
    'customer_mapping_review',
    'historical_order_excluded',
    'operator_escalated_review',
    'zero_balance_policy_review',
    'draft_review',
    'above_automatic_admission_limit',
})

RETRYABLE_ERRORS = frozenset({
    'routine_financial_retry',
    'erp_preflight:transport',
    'erp_staging:transport',
    'erp_preflight:http_error',
    'erp_staging:http_error',
    'target_error',
})

# Human-readable explanations for administrator-review blockers.
ADMIN_EXPLANATIONS = {
    'gateway_review': (
        'Payment method or transaction evidence is unsupported or inconsistent',
        'Verify the WooCommerce payment gateway, paid status, and Clover transaction reference before reconciling.',
    ),
    'cash_tender_review': (
        'Cash payment requires separate cash receipt verification',
        'Confirm actual cash tender through the reviewed cash receipt procedure.',
    ),
    'routine_financial_review': (
        'Payment or accounting reconciliation failed validation',
        'Inspect the Clover capture or ERP financial evidence for discrepancies before retrying.',
    ),
    'routine_financial_retry_exhausted': (
        'Automatic financial reconciliation retries were exhausted',
        'Verify ERP Sales Order, Sales Invoice, and Payment Entry state, then retry only after checking for prior commits.',
    ),
    'routine_exception_review': (
        'Order has an adverse status or refund requiring manual reconciliation',
        'Review WooCommerce order status, cancellation, or refund details and reconcile ERP and inventory manually.',
    ),
    'tax_review': (
        'Destination tax evidence is missing or does not match the order',
        'Obtain reviewed destination tax evidence before admitting this order.',
    ),
    'tax_classification_review': (
        'One or more ordered items lack an approved tax classification',
        'Review item tax classification in ERPNext and catalog mapping before retrying.',
    ),
    'tax_shipping_policy_review': (
        'Shipping taxability or freight item policy is missing for this order',
        'Approve the freight item and jurisdiction freight tax treatment before admitting.',
    ),
    'destination_jurisdiction_review': (
        'Shipping address jurisdiction could not be resolved to an approved tax profile',
        'Verify the full destination address and approved jurisdiction tax profile.',
    ),
    'tax_rate_review': (
        'WooCommerce tax rates do not match approved jurisdiction rates',
        'Verify effective tax rates and WooCommerce rate IDs for the destination jurisdiction.',
    ),
    'tax_checkout_mismatch_review': (
        'Checkout tax or discount amounts do not reconcile with the approved calculation',
        'Reconcile signed WooCommerce checkout totals against the reviewed tax calculation.',
    ),
    'tax_delivery_fee_review': (
        'Order includes a fee or unresolved retail delivery fee disposition',
        'Review fee applicability, exemption evidence, and separate fee accounting.',
    ),
    'tax_policy_expired_review': (
        'Tax policy or jurisdiction evidence is not effective for the order date',
        'Update or confirm the reviewed tax policy covering the checkout date.',
    ),
    'tax_sourcing_method_review': (
        'Shipping or pickup method is outside the reviewed tax sourcing policy',
        'Verify whether this fulfillment method is approved for the destination jurisdiction.',
    ),
    'tax_evidence_unavailable': (
        'Signed pre-payment checkout tax proof is missing or does not match the paid order',
        'Check checkout dates, tax policy version, and any edits made after checkout.',
    ),
    'channel_tax_review': (
        'Checkout tax evidence failed validation',
        'Inspect the signed WooCommerce tax evidence and active channel tax policy.',
    ),
    'channel_tax_configuration_review': (
        'Channel tax policy configuration is incomplete or invalid',
        'Verify the active channel tax policy and signing keys in RootedOps and ERPNext.',
    ),
    'promotion_policy_review': (
        'Coupon or discount is not covered by an approved promotion or gift policy',
        'Verify the WooCommerce coupon code, funding source, and applicable reviewed accounting policy.',
    ),
    'zero_balance_policy_review': (
        'Zero-balance order is not covered by an enabled reviewed accounting policy',
        'Review the discount, items, destination, and applicable owner-distribution or promotional policy.',
    ),
    'item_unmapped': (
        'One or more ordered products are not mapped in MushroomProcess catalog mapping',
        'If MushroomProcess stocks the product, link and activate it, then retry admission. '
        'Otherwise enter the order in ERPNext and fulfill it there; MushroomProcess has nothing to reserve.',
    ),
    'item_disabled': (
        'An ordered product mapping is currently disabled',
        'Review the product listing status in Inventory & Commerce Mapping.',
    ),
    'item_mapping_review': (
        'Ordered product SKU, ID, or catalog revision does not match the approved mapping',
        'Reconcile the SKU and WooCommerce product/variation ID in Inventory & Commerce Mapping.',
    ),
    'inventory_review': (
        'Insufficient sellable inventory is available to reserve this order',
        'Verify physical sellable stock in MushroomProcess before retrying admission.',
    ),
    'revision_conflict': (
        'Order revision conflict detected between WooCommerce and MushroomProcess',
        'Fetch the latest authoritative WooCommerce order state and reconcile revisions.',
    ),
    'commercial_review': (
        'Order line totals, currency, or commercial structure changed or failed validation',
        'Inspect the WooCommerce order lines, discounts, currency, and totals before reconciling.',
    ),
    'order_status_review': (
        'WooCommerce order status is not supported for automatic admission',
        'Check the order status in WordPress before taking action.',
    ),
    'order_payload_review': (
        'Authenticated order payload failed structural validation',
        'Inspect server diagnostics for the malformed or incomplete order field.',
    ),
    'customer_mapping_review': (
        'Customer identity could not be matched to an approved ERPNext customer',
        'Verify WooCommerce customer sync or configured guest customer mapping in ERPNext.',
    ),
    'historical_order_excluded': (
        'Historical migrated order is excluded from live fulfillment admission',
        'No action required; historical records remain audit-only.',
    ),
    'operator_escalated_review': (
        'Order was explicitly escalated for administrator review',
        'Review the recorded operator escalation note and resolve accounting or order issues.',
    ),
    'draft_review': (
        'ERPNext order draft policy validation failed',
        'Review ERPNext draft policy configuration and order preflight diagnostics.',
    ),
    'erp_staging:native_pricing': (
        'ERPNext native pricing validation rejected the order draft',
        'Verify ERPNext item price list rates and discount rules before retrying.',
    ),
    'erp_preflight:native_pricing': (
        'ERPNext native pricing preflight rejected the order draft',
        'Verify ERPNext item price list rates and discount rules before retrying.',
    ),
    'erp_preflight:permission': (
        'ERPNext rejected the admission request due to missing role permissions',
        'Verify ERPNext API user roles for commerce order staging.',
    ),
    'erp_staging:permission': (
        'ERPNext rejected order staging due to missing role permissions',
        'Verify ERPNext API user roles for commerce order staging.',
    ),
    'erp_preflight:tax_class': (
        'ERPNext authoritative item tax classification is missing or mismatched',
        'Update the approved ERPNext item tax classification before retrying.',
    ),
    'erp_staging:tax_class': (
        'ERPNext authoritative item tax classification is missing or mismatched',
        'Update the approved ERPNext item tax classification before retrying.',
    ),
    'owner_distribution_decision_required': (
        'This order looks like an owner gift, but no enabled owner-gift policy covers it',
        'Ask the owner or accounting to review the gift policy: coupon, items, amount and dates. '
        'Once a policy covers the order, the decision appears here.',
    ),
    'owner_distribution_review': (
        'The order does not meet the conditions of the approved owner-gift policy',
        'Compare the order with the policy: approved gift coupon, zero merchandise, shipping and tax, and no payment.',
    ),
    'promotional_distribution_decision_required': (
        'This free order needs a promotion decision, but no enabled promotion policy covers it',
        'Ask accounting to review the promotion policy: coupon, items, amount and dates. '
        'Once a policy covers the order, the decision appears here.',
    ),
    'shipping_discrepancy_decision_required': (
        'The shipping charge or method differs from policy, and no enabled exception policy covers it',
        'Compare the shipping method and charge in WooCommerce with the approved shipping policy. '
        'Ask accounting to review the policy or correct the order.',
    ),
    'tax_collection_scope_review': (
        'It is not confirmed whether sales tax must be collected for this destination',
        'Ask accounting to confirm registration and collection for the destination, then retry admission.',
    ),
    'tax_remittance_readiness_review': (
        'Tax was calculated, but paying it to this jurisdiction is not set up',
        'Ask accounting to complete the remittance setup for the jurisdiction, then retry admission.',
    ),
    'mapping_review': (
        'An ordered product could not be matched to its approved catalog mapping',
        'Check the SKU and WooCommerce product/variation ID in Inventory & Commerce Mapping, then retry admission.',
    ),
    'target_error': (
        'Admission stopped after repeated unexpected errors',
        'Ask an administrator to check the order worker log and the MushroomProcess and ERPNext connections. '
        'Retry only after checking which documents already exist.',
    ),
    'erp_preflight:transport': (
        'ERPNext could not be reached while checking the order',
        'Ask an administrator to check that ERPNext is running and reachable, then retry admission.',
    ),
    'erp_staging:transport': (
        'The connection to ERPNext was lost while creating the order',
        'Check whether ERPNext already has a Sales Order for this WooCommerce order, then retry admission.',
    ),
    'erp_preflight:http_error': (
        'ERPNext returned an error while checking the order',
        'Ask an administrator to check the ERPNext error log for this order, then retry admission.',
    ),
    'erp_staging:http_error': (
        'ERPNext returned an error while creating the order',
        'Check the ERPNext error log and whether a Sales Order already exists, then retry admission.',
    ),
    'erp_preflight:invalid_response': (
        'ERPNext answered the order check in an unexpected format',
        'Ask an administrator to compare the installed ERPNext commerce app version with RootedOps.',
    ),
    'erp_staging:invalid_response': (
        'ERPNext answered the order creation in an unexpected format',
        'Check whether a Sales Order already exists. Then compare the installed ERPNext commerce app version with RootedOps.',
    ),
    # Steps reported by admission_status() when the receipt itself has no error.
    'review_and_admit': (
        'The order was received but has not been admitted to MushroomProcess',
        'Ask an administrator to check that automatic admission is running, then refresh.',
    ),
    'finish_erp_target': (
        'Stock is held, but the ERPNext order was not created',
        'Ask an administrator to check the order worker and ERPNext, then retry admission.',
    ),
    'review_order_status': (
        'The WooCommerce order is not in a status that can be fulfilled',
        'Check the order status, payment and any cancellation in WooCommerce.',
    ),
    'reconcile_delivery_revision': (
        'WooCommerce has a newer version of this order than the one admitted',
        'Check what changed in WooCommerce. Hold preparation until the newer version is admitted.',
    ),
    'verify_financial_evidence_and_reservation': (
        'The payment is not verified yet, so the stock reservation is not confirmed',
        'This normally finishes by itself within a few minutes; refresh to see it. '
        'If it does not, check the payment in WooCommerce and Clover, and ask accounting if it is missing.',
    ),
    'verify_invoice_link': (
        'The ERPNext Sales Invoice is not linked to the order yet',
        'Ask accounting to check the Sales Invoice for this order in ERPNext, then refresh.',
    ),
    'above_automatic_admission_limit': (
        'Order total exceeds the approved automatic admission ceiling',
        'Verify the existing Clover capture and review the order with accounting. Confirm the current ERP admission ceiling or document the disposition of the capture.',
    ),
}

EMAIL_RE = re.compile(r'^[a-z0-9.!#$%&\'*+/=?^_`{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+$')
REFERENCE_RE = re.compile(r'^[A-Za-z0-9_.:/# -]{0,128}$')
DECISION_NAMES = frozenset({
    'approve_owner_gift',
    'approve_promotional_distribution',
    'approve_shipping_exception',
    'escalate_administrator',
})
TREATMENT_BY_DECISION = {
    'approve_owner_gift': 'owner_distribution',
    'approve_promotional_distribution': 'promotional_expense',
    'approve_shipping_exception': 'shipping_policy_exception',
    'escalate_administrator': None,
}


def _money(value):
    if isinstance(value, bool) or value is None:
        raise ValueError('Invalid money')
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0 or amount != amount.quantize(Decimal('.01')):
        raise ValueError('Invalid nonnegative cents')
    return amount


def normalize_actor(actor):
    """Normalize and validate an authenticated operator email. Never accepts 'system'."""
    if not isinstance(actor, str):
        return None
    cleaned = actor.strip().lower()
    if not cleaned or cleaned == 'system' or len(cleaned) > 254:
        return None
    if not EMAIL_RE.fullmatch(cleaned):
        return None
    return cleaned


def actor_roles_for(actor, config):
    """Resolve server-side delegated roles for an actor. Fail-closed by default."""
    normalized = normalize_actor(actor)
    if not normalized or not isinstance(config, dict):
        return []
    guided = config.get('guided_decisions')
    if not isinstance(guided, dict):
        return []
    authorities = guided.get('authorities')
    if not isinstance(authorities, dict):
        return []
    roles = set()
    actors_map = authorities.get('actors')
    if isinstance(actors_map, dict):
        for email, assigned in actors_map.items():
            if normalize_actor(email) == normalized and isinstance(assigned, list):
                for role in assigned:
                    if isinstance(role, str) and role.strip():
                        roles.add(role.strip().lower())
    roles_map = authorities.get('roles')
    if isinstance(roles_map, dict):
        for role, members in roles_map.items():
            if isinstance(role, str) and role.strip() and isinstance(members, list):
                if any(normalize_actor(member) == normalized for member in members):
                    roles.add(role.strip().lower())
    return sorted(roles)


def actor_authorized_for(actor_roles, required_roles):
    if not actor_roles or not required_roles:
        return False
    return bool({r.lower() for r in actor_roles} & {r.lower() for r in required_roles})


def extract_order_amounts(raw_order):
    """Extract redacted monetary, coupon, and shipping summary without customer PII."""
    if not isinstance(raw_order, dict):
        return None
    try:
        line_items = raw_order.get('line_items') or []
        subtotal = sum((_money(row.get('subtotal', '0.00')) for row in line_items), Decimal('0.00'))
        net_merchandise = sum((_money(row.get('total', '0.00')) for row in line_items), Decimal('0.00'))
        discount_total = _money(raw_order.get('discount_total', '0.00'))
        shipping_total = _money(raw_order.get('shipping_total', '0.00'))
        tax_total = _money(raw_order.get('total_tax', '0.00'))
        total = _money(raw_order.get('total', '0.00'))
    except (ValueError, InvalidOperation, TypeError):
        return None
    coupons = sorted({
        str(row.get('code') or '').strip().lower()
        for row in (raw_order.get('coupon_lines') or [])
        if str(row.get('code') or '').strip()
    })
    shipping_lines = raw_order.get('shipping_lines') or []
    shipping_method = None
    if len(shipping_lines) == 1:
        method_id = str(shipping_lines[0].get('method_id') or '').strip()
        instance_id = str(shipping_lines[0].get('instance_id') or '').strip()
        if method_id:
            shipping_method = f'{method_id}:{instance_id}' if instance_id else method_id
    return {
        'currency': str(raw_order.get('currency') or 'USD'),
        'subtotal': format(subtotal, '.2f'),
        'merchandise_net': format(net_merchandise, '.2f'),
        'discount_total': format(discount_total, '.2f'),
        'shipping_total': format(shipping_total, '.2f'),
        'tax_total': format(tax_total, '.2f'),
        'total': format(total, '.2f'),
        'coupon_codes': coupons,
        'shipping_method': shipping_method,
        'item_count': sum(int(row.get('quantity') or 0) for row in line_items if isinstance(row.get('quantity'), int)),
    }


def compute_commercial_sha256(raw_order, identity, *, payload=None, mappings=None):
    """Return exact commercial_sha256 for zero-balance orders matching orders.py."""
    if isinstance(payload, dict) and payload.get('commercial_sha256'):
        return payload['commercial_sha256']
    if not isinstance(raw_order, dict) or not isinstance(identity, dict):
        return None
    try:
        if _money(raw_order.get('total', '0.00')) != Decimal('0.00'):
            return None
        if raw_order.get('payment_method', '') != '' or raw_order.get('transaction_id', '') != '':
            return None
        if raw_order.get('refunds'):
            return None
        from orders import normalize_order
        if not mappings:
            return None
        pilot_items = frozenset(
            entry['erp_item_code'] for entry in mappings.values()
            if isinstance(entry, dict) and entry.get('erp_item_code')
        )
        normalized = normalize_order(
            raw_order, identity, mappings,
            {'clover_payments': 'clover', '': 'manual_unpaid', 'cod': 'cash'},
            pilot_items=pilot_items, reviewed_mapping=True, clover_capture_pilot=True,
        )
        return normalized.get('commercial_sha256')
    except Exception:
        return None


def has_hard_stop_evidence(raw_order):
    """Fail-closed check for conditions no approval button may ever bypass."""
    if not isinstance(raw_order, dict):
        return True, 'order_payload_review', 'Authenticated order payload is unavailable for policy evaluation.'
    if (raw_order.get('created_via') == 'rootedops-ecwid-history'
            or raw_order.get('payment_method') == 'ecwid_history'
            or any(row.get('key') == '_rootedops_ecwid_history_key' for row in raw_order.get('meta_data', []))):
        return True, 'historical_order_excluded', 'Historical migrated orders cannot be approved for live admission.'
    status = raw_order.get('status')
    if status not in ('processing', 'completed'):
        return True, 'order_status_review', f'Order status "{status}" is not eligible for guided admission approval.'
    if raw_order.get('refunds'):
        return True, 'routine_exception_review', 'Order includes refund records that require administrator reconciliation.'
    if raw_order.get('fee_lines'):
        return True, 'tax_delivery_fee_review', 'Order includes additional fee lines that cannot be approved via guided decisions.'
    if raw_order.get('prices_include_tax') is not False:
        return True, 'commercial_review', 'Tax-inclusive pricing requires administrator accounting review.'
    line_items = raw_order.get('line_items') or []
    if not line_items:
        return True, 'commercial_review', 'Order has no line items.'
    try:
        subtotal = sum((_money(row['subtotal']) for row in line_items), Decimal('0.00'))
        net = sum((_money(row['total']) for row in line_items), Decimal('0.00'))
        discount = _money(raw_order['discount_total'])
        discount_tax = _money(raw_order['discount_tax'])
        shipping = _money(raw_order['shipping_total'])
        shipping_tax = _money(raw_order['shipping_tax'])
        cart_tax = _money(raw_order['cart_tax'])
        total_tax = _money(raw_order['total_tax'])
        total = _money(raw_order['total'])
        if any(_money(row['subtotal']) < _money(row['total']) for row in line_items):
            raise ValueError('line subtotal < total')
        if subtotal - net != discount:
            raise ValueError('discount mismatch')
        if shipping != sum((_money(row['total']) for row in raw_order.get('shipping_lines', [])), Decimal('0.00')):
            raise ValueError('shipping mismatch')
        if shipping_tax != sum((_money(row['total_tax']) for row in raw_order.get('shipping_lines', [])), Decimal('0.00')):
            raise ValueError('shipping tax mismatch')
        if cart_tax != sum((_money(row['total_tax']) for row in line_items), Decimal('0.00')):
            raise ValueError('cart tax mismatch')
        if total_tax != cart_tax + shipping_tax or total != net + shipping + total_tax:
            raise ValueError('total mismatch')
        if discount > 0:
            coupons = raw_order.get('coupon_lines') or []
            if (not coupons or any(not str(c.get('code') or '').strip() for c in coupons)
                    or sum((_money(c['discount']) for c in coupons), Decimal('0.00')) != discount
                    or sum((_money(c['discount_tax']) for c in coupons), Decimal('0.00')) != discount_tax):
                raise ValueError('coupon mismatch')
    except (KeyError, ValueError, TypeError, InvalidOperation):
        return True, 'commercial_review', 'Order totals, taxes, shipping, or coupon amounts do not reconcile.'

    payment_method = str(raw_order.get('payment_method') or '')
    tx_id = str(raw_order.get('transaction_id') or '')
    if total == Decimal('0.00'):
        if payment_method != '' or tx_id != '':
            return True, 'gateway_review', 'Zero-balance order contains contradictory payment method or transaction reference.'
    else:
        if payment_method != 'clover_payments' or not tx_id:
            return True, 'gateway_review', 'Paid order lacks a verified Clover payment reference.'
    return False, None, None


def _order_day(raw_order):
    created = raw_order.get('date_created_gmt') or ''
    return datetime.strptime(created, '%Y-%m-%dT%H:%M:%S').date().isoformat()


def _destination_covered_for_zero_balance(raw_order, config, policy):
    """Verify destination has reviewed zero-consideration / destination tax coverage."""
    shipping_lines = raw_order.get('shipping_lines') or []
    if len(shipping_lines) != 1:
        return False
    method = f"{shipping_lines[0].get('method_id', '')}:{shipping_lines[0].get('instance_id', '')}"
    pickup = shipping_lines[0].get('method_id') in ('local_pickup', 'pickup_location')
    tax_policy = (config or {}).get('channel_tax_policy') or {}
    if pickup:
        return method in (tax_policy.get('pickup') or {}) or method in (policy.get('shipping_methods') or [])
    try:
        address, addr_ref = address_identity(raw_order.get('shipping') or {})
    except (ValueError, TypeError, AttributeError, KeyError):
        return False
    if addr_ref in (policy.get('destinations') or {}):
        return True
    if addr_ref in (tax_policy.get('destinations') or {}):
        return True
    domestic = (address['country'] == 'US' and address['state'] in US_DESTINATIONS
                and bool(re.fullmatch(r'[0-9]{5}(?:-[0-9]{4})?', address['postcode'])))
    if domestic and address['state'] != 'AK' and address['state'] in (tax_policy.get('zero_consideration') or {}):
        return True
    if domestic and address['state'] not in ('AK', 'CO') and address['state'] in (tax_policy.get('no_collection') or {}):
        return True
    return False


def _match_zero_balance_guided_policy(raw_order, config, section_key, *, item_codes=None):
    guided = ((config or {}).get('guided_decisions') or {}).get(section_key)
    if not isinstance(guided, dict) or guided.get('enabled') is not True:
        return None
    if (guided.get('version') != 1 or not str(guided.get('policy_id') or '').strip()
            or not str(guided.get('review_reference') or '').strip()):
        return None
    try:
        day = _order_day(raw_order)
        if not (guided['valid_from'] <= day <= (day if guided['valid_through'] is None else guided['valid_through'])):
            return None
        total = _money(raw_order['total'])
        shipping = _money(raw_order['shipping_total'])
        tax = _money(raw_order['total_tax'])
        discount = _money(raw_order['discount_total'])
        max_discount = _money(guided['max_discount'])
    except (KeyError, ValueError, TypeError, InvalidOperation):
        return None
    if total != Decimal('0.00') or shipping != Decimal('0.00') or tax != Decimal('0.00'):
        return None
    if not (Decimal('0.00') < discount <= max_discount):
        return None
    coupons = [str(c.get('code') or '').strip().lower() for c in (raw_order.get('coupon_lines') or [])]
    allowed_coupons = {str(c).strip().lower() for c in (guided.get('coupon_codes') or []) if str(c).strip()}
    if not coupons or not allowed_coupons or set(coupons) - allowed_coupons:
        return None
    shipping_lines = raw_order.get('shipping_lines') or []
    if len(shipping_lines) != 1:
        return None
    method = f"{shipping_lines[0].get('method_id', '')}:{shipping_lines[0].get('instance_id', '')}"
    allowed_methods = guided.get('shipping_methods')
    if allowed_methods and method not in allowed_methods:
        return None
    if item_codes is not None:
        allowed_items = guided.get('items')
        if allowed_items and (set(item_codes) - set(allowed_items)):
            return None
    if not _destination_covered_for_zero_balance(raw_order, config, guided):
        return None
    return {
        'policy_id': guided['policy_id'],
        'version': guided['version'],
        'treatment': section_key,
        'review_reference': guided['review_reference'],
        'valid_from': guided['valid_from'],
        'valid_through': guided['valid_through'],
        'max_discount': format(max_discount, '.2f'),
        'required_roles': [str(r).strip().lower() for r in (guided.get('required_roles') or ['owner', 'accounting'])],
    }


def _match_shipping_discrepancy_policy(raw_order, error_code, config):
    if error_code not in ('tax_sourcing_method_review', 'shipping_discrepancy_decision_required'):
        return None
    guided = ((config or {}).get('guided_decisions') or {}).get('shipping_discrepancy')
    if not isinstance(guided, dict) or guided.get('enabled') is not True:
        return None
    if (guided.get('version') != 1 or not str(guided.get('policy_id') or '').strip()
            or not str(guided.get('review_reference') or '').strip()):
        return None
    try:
        day = _order_day(raw_order)
        if not (guided['valid_from'] <= day <= (day if guided['valid_through'] is None else guided['valid_through'])):
            return None
        shipping = _money(raw_order['shipping_total'])
        shipping_tax = _money(raw_order['shipping_tax'])
        max_variance = _money(guided['max_shipping_variance'])
    except (KeyError, ValueError, TypeError, InvalidOperation):
        return None
    if shipping_tax != Decimal('0.00') or shipping > max_variance:
        return None
    shipping_lines = raw_order.get('shipping_lines') or []
    if len(shipping_lines) != 1:
        return None
    method = f"{shipping_lines[0].get('method_id', '')}:{shipping_lines[0].get('instance_id', '')}"
    if method not in (guided.get('allowed_shipping_methods') or []):
        return None
    return {
        'policy_id': guided['policy_id'],
        'version': guided['version'],
        'treatment': 'shipping_policy_exception',
        'review_reference': guided['review_reference'],
        'valid_from': guided['valid_from'],
        'valid_through': guided['valid_through'],
        'max_shipping_variance': format(max_variance, '.2f'),
        'required_roles': [
            str(r).strip().lower()
            for r in (guided.get('required_roles') or ['owner', 'accounting', 'fulfillment_manager'])
        ],
    }


def is_automatic_zero_balance(raw_order, config, *, item_codes=None):
    """Return True if a zero-balance order is already covered by automatic routine policy."""
    routine = (config or {}).get('routine_order_policy') or {}
    if routine.get('enabled') is not True:
        return False
    if routine.get('gift_only') is True:
        gift_coupon = routine.get('gift_coupon_code')
        coupons = [str(c.get('code') or '').strip().lower() for c in (raw_order.get('coupon_lines') or [])]
        return bool(gift_coupon and coupons == [gift_coupon.lower()])
    promo = routine.get('zero_promotion') or {}
    if promo.get('enabled') is not True:
        return False
    try:
        discount = _money(raw_order['discount_total'])
        max_discount = _money(promo['max_discount'])
    except (KeyError, ValueError, TypeError, InvalidOperation):
        return False
    coupons = [str(c.get('code') or '').strip().lower() for c in (raw_order.get('coupon_lines') or [])]
    allowed = {str(c).strip().lower() for c in (promo.get('coupon_codes') or [])}
    if not coupons or set(coupons) - allowed or not (Decimal('0.00') < discount <= max_discount):
        return False
    if item_codes is not None and promo.get('items') and (set(item_codes) - set(promo['items'])):
        return False
    return True


def _extract_item_codes(raw_order, payload, config):
    if isinstance(payload, dict) and isinstance(payload.get('lines'), list) and payload['lines']:
        return [row['erp_item_code'] for row in payload['lines'] if row.get('erp_item_code')]
    mappings = (config or {}).get('mappings') or {}
    if not isinstance(raw_order, dict) or not mappings:
        return None
    codes = []
    for line in raw_order.get('line_items') or []:
        key = str(line.get('variation_id') or line.get('product_id') or '')
        entry = mappings.get(key)
        if not isinstance(entry, dict) or entry.get('enabled', True) is not True:
            return None
        if entry.get('sku') != line.get('sku') or not entry.get('erp_item_code'):
            return None
        codes.append(entry['erp_item_code'])
    return codes if codes else None


def _build_guided_blocker(raw_order, error_code, config, actor_norm, actor_roles, amounts, item_codes):
    hard_stop, stop_code, stop_msg = has_hard_stop_evidence(raw_order)
    if hard_stop:
        return None, stop_code, stop_msg
    if error_code in HARD_STOP_ERRORS:
        return None, None, None

    owner_policy = _match_zero_balance_guided_policy(raw_order, config, 'owner_distribution', item_codes=item_codes)
    promo_policy = _match_zero_balance_guided_policy(raw_order, config, 'promotional_expense', item_codes=item_codes)
    shipping_policy = _match_shipping_discrepancy_policy(raw_order, error_code, config)

    allowed = []
    escalate_roles = sorted({
        *(owner_policy['required_roles'] if owner_policy else []),
        *(promo_policy['required_roles'] if promo_policy else []),
        *(shipping_policy['required_roles'] if shipping_policy else []),
        'owner', 'accounting', 'fulfillment_manager',
    })

    if owner_policy or promo_policy:
        coupons_text = ', '.join(amounts['coupon_codes']) if amounts and amounts['coupon_codes'] else 'none'
        amt_desc = (
            f"${amounts['total']} balance (${amounts['subtotal']} merchandise, "
            f"-${amounts['discount_total']} discount via coupon '{coupons_text}', "
            f"${amounts['shipping_total']} shipping, ${amounts['tax_total']} tax, no payment)"
        ) if amounts else '$0.00 balance order with no payment'
        primary = owner_policy or promo_policy

        if owner_policy:
            can_owner = actor_authorized_for(actor_roles, owner_policy['required_roles'])
            allowed.append({
                'decision': 'approve_owner_gift',
                'label': 'Confirm personal gift from owner',
                'tooltip': (
                    f"Applies reviewed owner-distribution policy {owner_policy['policy_id']} "
                    f"(v{owner_policy['version']}), submits the $0.00 ERP Sales Order and stock-neutral "
                    f"Sales Invoice with no Payment Entry, and automatically resumes inventory reservation."
                ),
                'treatment': 'owner_distribution',
                'policy_id': owner_policy['policy_id'],
                'policy_version': owner_policy['version'],
                'requires_reason': True,
                'requires_reference': False,
                'confirm_text': 'Confirm personal owner gift (no Payment Entry) and resume admission',
                'required_roles': owner_policy['required_roles'],
                'actor_authorized': can_owner,
            })
        if promo_policy:
            can_promo = actor_authorized_for(actor_roles, promo_policy['required_roles'])
            allowed.append({
                'decision': 'approve_promotional_distribution',
                'label': 'Approve promotional distribution',
                'tooltip': (
                    f"Applies reviewed promotional-expense policy {promo_policy['policy_id']} "
                    f"(v{promo_policy['version']}), submits the $0.00 ERP Sales Order and stock-neutral "
                    f"Sales Invoice with no Payment Entry, and automatically resumes inventory reservation."
                ),
                'treatment': 'promotional_expense',
                'policy_id': promo_policy['policy_id'],
                'policy_version': promo_policy['version'],
                'requires_reason': True,
                'requires_reference': False,
                'confirm_text': 'Approve promotional distribution (no Payment Entry) and resume admission',
                'required_roles': promo_policy['required_roles'],
                'actor_authorized': can_promo,
            })

        can_escalate = actor_authorized_for(actor_roles, escalate_roles)
        allowed.append({
            'decision': 'escalate_administrator',
            'label': 'Escalate to administrator review',
            'tooltip': 'Declines guided approval and holds this order for administrator accounting review.',
            'treatment': None,
            'policy_id': primary['policy_id'],
            'policy_version': primary['version'],
            'requires_reason': True,
            'requires_reference': False,
            'confirm_text': 'Hold order for administrator review',
            'required_roles': escalate_roles,
            'actor_authorized': can_escalate,
        })

        if owner_policy and not promo_policy:
            code = 'owner_gift_confirmation_required'
            title = 'Personal gift from owner confirmation required'
            question = 'Is this order a personal gift from the owner?'
            explanation = (
                f'This {amt_desc} matches reviewed owner-distribution policy '
                f'{owner_policy["policy_id"]}. Confirm whether this order is a personal gift from '
                f'the owner before posting zero-balance accounting and releasing inventory.'
            )
            consequences = [
                'Submit ERPNext Sales Order and stock-neutral $0.00 Sales Invoice recorded as owner distribution',
                'No Payment Entry will be created for this $0.00 transaction',
                'Confirm MushroomProcess inventory reservation so fulfillment staff can assign and ship',
            ]
        elif promo_policy and not owner_policy:
            code = 'promotional_distribution_confirmation_required'
            title = 'Promotional distribution confirmation required'
            question = 'Confirm promotional distribution treatment for this $0.00 order?'
            explanation = (
                f'This {amt_desc} matches reviewed promotional policy '
                f'{promo_policy["policy_id"]}. Confirm promotional distribution treatment '
                f'before posting zero-balance accounting and releasing inventory.'
            )
            consequences = [
                'Submit ERPNext Sales Order and stock-neutral $0.00 Sales Invoice recorded as promotional expense',
                'No Payment Entry will be created for this $0.00 transaction',
                'Confirm MushroomProcess inventory reservation so fulfillment staff can assign and ship',
            ]
        else:
            code = 'zero_balance_purpose_confirmation_required'
            title = 'Business purpose required for $0.00 order'
            question = 'Is this $0.00 order a personal gift from the owner or an approved promotional distribution?'
            explanation = (
                f'This {amt_desc} is eligible for either reviewed owner-distribution or '
                f'promotional-expense treatment. Select the exact business purpose before releasing inventory.'
            )
            consequences = [
                'Submit ERPNext Sales Order and stock-neutral $0.00 Sales Invoice under the chosen reviewed treatment',
                'No Payment Entry will be created for this $0.00 transaction',
                'Confirm MushroomProcess inventory reservation so fulfillment staff can assign and ship',
            ]

        any_authorized = any(opt['actor_authorized'] for opt in allowed if opt['decision'] != 'escalate_administrator')
        required_roles = sorted({r for opt in allowed if opt['decision'] != 'escalate_administrator' for r in opt['required_roles']})
        return {
            'code': code,
            'category': 'guided_decision',
            'title': title,
            'question': question,
            'explanation': explanation,
            'next_action': (
                'Choose a decision below and enter a brief reason to automatically resume admission.'
                if any_authorized else
                f'Waiting for an operator with {", ".join(required_roles)} authority to confirm this decision.'
            ),
            'policy': {
                'policy_id': primary['policy_id'],
                'version': primary['version'],
                'treatment': primary['treatment'],
                'review_reference': primary['review_reference'],
                'valid_from': primary['valid_from'],
                'valid_through': primary['valid_through'],
                'max_discount': primary['max_discount'],
            },
            'required_evidence': [
                'Authenticated WooCommerce order receipt with $0.00 balance and no payment transaction',
                'Reviewed destination tax coverage and approved item classifications',
                'Brief operator reason recorded with actor identity and timestamp',
            ],
            'proposed_accounting_consequences': consequences,
            'authorization': {
                'required_roles': required_roles,
                'actor': actor_norm,
                'actor_roles': actor_roles,
                'actor_authorized': any_authorized,
                'denial_reason': None if any_authorized else (
                    'Sign in with an authorized account holding '
                    + ' or '.join(required_roles) + ' delegated authority.'
                ),
            },
            'allowed_decisions': allowed,
        }, None, None

    if shipping_policy:
        can_ship = actor_authorized_for(actor_roles, shipping_policy['required_roles'])
        can_escalate = actor_authorized_for(actor_roles, escalate_roles)
        ship_amt = amounts['shipping_total'] if amounts else '0.00'
        method = amounts['shipping_method'] if amounts else 'unknown'
        allowed = [
            {
                'decision': 'approve_shipping_exception',
                'label': 'Approve discretionary shipping exception',
                'tooltip': (
                    f"Applies reviewed shipping policy {shipping_policy['policy_id']} "
                    f"(v{shipping_policy['version']}) for method {method} (${ship_amt}) without altering tax treatment."
                ),
                'treatment': 'shipping_policy_exception',
                'policy_id': shipping_policy['policy_id'],
                'policy_version': shipping_policy['version'],
                'requires_reason': True,
                'requires_reference': False,
                'confirm_text': 'Approve discretionary shipping exception and resume admission',
                'required_roles': shipping_policy['required_roles'],
                'actor_authorized': can_ship,
            },
            {
                'decision': 'escalate_administrator',
                'label': 'Escalate to administrator review',
                'tooltip': 'Declines shipping exception approval and holds this order for administrator review.',
                'treatment': None,
                'policy_id': shipping_policy['policy_id'],
                'policy_version': shipping_policy['version'],
                'requires_reason': True,
                'requires_reference': False,
                'confirm_text': 'Hold order for administrator review',
                'required_roles': escalate_roles,
                'actor_authorized': can_escalate,
            },
        ]
        return {
            'code': 'shipping_discrepancy_confirmation_required',
            'category': 'guided_decision',
            'title': 'Discretionary shipping exception review',
            'question': f'Approve discretionary shipping method "{method}" (${ship_amt}) under policy {shipping_policy["policy_id"]}?',
            'explanation': (
                f'This order uses shipping method "{method}" (${ship_amt}, $0.00 shipping tax), '
                f'which is within reviewed shipping exception policy {shipping_policy["policy_id"]} '
                f'(limit ${shipping_policy["max_shipping_variance"]}).'
            ),
            'next_action': (
                'Confirm the shipping exception below to resume automatic admission.'
                if can_ship else
                f'Waiting for {", ".join(shipping_policy["required_roles"])} authority to review this shipping exception.'
            ),
            'policy': {
                'policy_id': shipping_policy['policy_id'],
                'version': shipping_policy['version'],
                'treatment': shipping_policy['treatment'],
                'review_reference': shipping_policy['review_reference'],
                'valid_from': shipping_policy['valid_from'],
                'valid_through': shipping_policy['valid_through'],
                'max_shipping_variance': shipping_policy['max_shipping_variance'],
            },
            'required_evidence': [
                'Authenticated WooCommerce order receipt with verified payment and zero shipping tax discrepancy',
                'Shipping method and amount within reviewed discretionary shipping policy bounds',
                'Brief operator reason recorded with actor identity and timestamp',
            ],
            'proposed_accounting_consequences': [
                'Proceed with normal ERPNext Sales Order, Sales Invoice, and verified Payment Entry (if paid)',
                'Shipping tax treatment remains unchanged under reviewed policy',
                'Confirm MushroomProcess inventory reservation for physical fulfillment',
            ],
            'authorization': {
                'required_roles': shipping_policy['required_roles'],
                'actor': actor_norm,
                'actor_roles': actor_roles,
                'actor_authorized': can_ship,
                'denial_reason': None if can_ship else (
                    'Requires ' + ' or '.join(shipping_policy['required_roles']) + ' delegated authority.'
                ),
            },
            'allowed_decisions': allowed,
        }, None, None

    return None, None, None


def _redacted_decision(row):
    if not isinstance(row, dict):
        return None
    return {
        'decision_id': str(row['decision_id']),
        'revision': row['revision'],
        'event_id': row['event_id'],
        'commercial_sha256': row.get('commercial_sha256'),
        'blocker_code': row['blocker_code'],
        'decision': row['decision'],
        'treatment': row.get('treatment'),
        'policy_id': row['policy_id'],
        'policy_version': row['policy_version'],
        'policy_reference': row['policy_reference'],
        'actor': row['actor'],
        'actor_roles': list(row.get('actor_roles') or []),
        'reason': row['reason'],
        'supporting_reference': row.get('supporting_reference'),
        'status': row['status'],
        'outcome': row['outcome'],
        'outcome_detail': row.get('outcome_detail'),
        'decided_at': row.get('decided_at'),
        'outcome_updated_at': row.get('outcome_updated_at'),
    }


def _cash_due(report, raw_order, ledger):
    """Restate the report of an admitted cash order whose payment is not posted yet. True while cash is due."""
    if (not isinstance(raw_order, dict) or raw_order.get('payment_method') != 'cod' or ledger.get('payment_entry')
            or report.get('next_step') not in ('verify_financial_evidence_and_reservation', 'verify_invoice_link')):
        return False
    released = report['next_step'] == 'verify_invoice_link'
    report.update(payment_evidence='cash_due', fulfillment_prerequisites_verified=released,
                  next_step='review_fulfillment_workspace' if released else 'await_cash_receipt',
                  admission_stage='fulfillment' if released else 'payment')
    return True


def evaluate_admission(base_report, *, receipts, ledger, raw_order=None, payload=None, config=None,
                       decisions=None, actor=None, site=None, order_id=None):
    """Augment an admission_status() report with typed blockers, amounts, and operational states."""
    report = dict(base_report)
    cash_due = _cash_due(report, raw_order, ledger)
    actor_norm = normalize_actor(actor)
    actor_roles = actor_roles_for(actor_norm, config)
    amounts = extract_order_amounts(raw_order)

    latest = max(enumerate(receipts), key=lambda pair: (pair[1]['revision'], pair[0]))[1] if receipts else None
    pending = next((r for r in receipts if r['state'] in ('pending', 'leased', 'dead')), None) if receipts else None
    current = pending or latest

    identity = None
    if current and site and order_id:
        identity = {
            'provider': 'woocommerce',
            'site_key': site,
            'external_order_id': str(order_id),
            'revision': current['revision'],
            'event_id': current['event_id'],
        }
    commercial_sha256 = compute_commercial_sha256(
        raw_order, identity, payload=payload, mappings=(config or {}).get('mappings'),
    ) if current else None

    order_identity = {
        'provider': 'woocommerce',
        'site_key': site,
        'external_order_id': str(order_id) if order_id is not None else None,
        'revision': current['revision'] if current else None,
        'event_id': current['event_id'] if current else None,
        'commercial_sha256': commercial_sha256,
    }

    history = [_redacted_decision(d) for d in (decisions or [])]
    active_decision = next(
        (d for d in history
         if current and d['revision'] == current['revision']
         and d['event_id'] == current['event_id']
         and d['status'] in ('approved', 'escalated')),
        None,
    )

    error = current['last_error'] if current else None
    state = current['state'] if current else None

    blocker = None
    if report.get('fulfillment_prerequisites_verified'):
        op_state = 'ready_for_fulfillment'
        summary = 'Order admission is complete and inventory reservation is confirmed. Ready for product assignment.'
        if cash_due:
            summary += ' The customer still has to pay in cash.'
    elif cash_due:
        op_state = 'processing'
        summary = ('The order is admitted and its stock is held. '
                   'Record the cash payment on the Fulfillment page to release it for preparation.')
    elif not current:
        op_state = 'processing'
        summary = 'Waiting for the authenticated WooCommerce order receipt to arrive in the intake inbox.'
    elif active_decision and active_decision['status'] == 'escalated':
        op_state = 'administrator_review_required'
        summary = (
            f"Escalated to administrator review by {active_decision['actor']}: "
            f"{active_decision['reason']}"
        )
        blocker = {
            'code': 'operator_escalated_review',
            'category': 'administrator_review',
            'title': 'Escalated for administrator review',
            'question': None,
            'explanation': summary,
            'next_action': 'Administrator must review the order and resolve any accounting or fulfillment exceptions.',
            'policy': None,
            'required_evidence': ['Administrator accounting/order verification'],
            'proposed_accounting_consequences': ['Order remains held until administrator resolution'],
            'authorization': {
                'required_roles': ['administrator'],
                'actor': actor_norm,
                'actor_roles': actor_roles,
                'actor_authorized': False,
                'denial_reason': 'Escalated orders require administrator resolution.',
            },
            'allowed_decisions': [],
        }
    elif active_decision and active_decision['status'] == 'approved' and state in ('pending', 'leased') and not error:
        op_state = 'processing'
        summary = (
            f"Decision '{active_decision['decision']}' approved by {active_decision['actor']} "
            f"(policy {active_decision['policy_id']}). Automatic admission is resuming."
        )
    elif state == 'leased' or (report.get('next_step') == 'await_completed_checkout'):
        op_state = 'processing'
        summary = (
            'Waiting for WooCommerce checkout completion before running admission.'
            if report.get('next_step') == 'await_completed_checkout'
            else 'The background admission worker is currently processing this order.'
        )
    elif state == 'pending' and not error:
        op_state = 'processing'
        summary = 'Order is queued for automatic admission by the background worker.'
    elif error == 'routine_financial_retry' or (state == 'pending' and error in RETRYABLE_ERRORS):
        op_state = 'automatic_retry_pending'
        next_at = report.get('financial_next_attempt_at')
        when = f' (next attempt at {next_at})' if next_at else ''
        summary = f'A temporary ERP or payment verification error occurred. Automatic retry is scheduled{when}.'
        blocker = {
            'code': error,
            'category': 'automatic_retry',
            'title': 'Temporary processing error — automatic retry pending',
            'question': None,
            'explanation': summary,
            'next_action': 'No manual action needed; the background worker will retry automatically.',
            'policy': None,
            'required_evidence': [],
            'proposed_accounting_consequences': ['Existing holds and ERP documents will be reconciled idempotently on retry'],
            'authorization': {
                'required_roles': [],
                'actor': actor_norm,
                'actor_roles': actor_roles,
                'actor_authorized': False,
                'denial_reason': None,
            },
            'allowed_decisions': [],
        }
    else:
        item_codes = _extract_item_codes(raw_order, payload, config)
        guided_blocker = None
        stop_code = None
        stop_msg = None
        # Only evaluate guided decisions when not already approved for this exact receipt
        # and when the failure is a recognized decision or policy/shipping hold.
        if (not active_decision and raw_order is not None
                and error in (
                    'owner_distribution_decision_required',
                    'promotional_distribution_decision_required',
                    'shipping_discrepancy_decision_required',
                    'promotion_policy_review',
                    'owner_distribution_review',
                    'tax_sourcing_method_review',
                    None,
                )):
            guided_blocker, stop_code, stop_msg = _build_guided_blocker(
                raw_order, error, config, actor_norm, actor_roles, amounts, item_codes,
            )

        if guided_blocker is not None:
            op_state = 'decision_required'
            blocker = guided_blocker
            summary = f"{guided_blocker['title']}: {guided_blocker['question']}"
        elif report.get('safe_retry_event_id') and error in RETRYABLE_ERRORS:
            op_state = 'automatic_retry_pending'
            summary = 'Temporary infrastructure error paused admission after inventory hold. Use Retry admission to resume safely.'
            blocker = {
                'code': error,
                'category': 'automatic_retry',
                'title': 'Recoverable infrastructure error',
                'question': None,
                'explanation': summary,
                'next_action': 'Click Retry admission to safely resume without duplicating inventory holds or ERP documents.',
                'policy': None,
                'required_evidence': [],
                'proposed_accounting_consequences': ['Existing holds and ERP documents are verified before continuing'],
                'authorization': {
                    'required_roles': [],
                    'actor': actor_norm,
                    'actor_roles': actor_roles,
                    'actor_authorized': False,
                    'denial_reason': None,
                },
                'allowed_decisions': [],
            }
        else:
            op_state = 'administrator_review_required'
            effective_code = error or stop_code or report.get('next_step') or 'administrator_review'
            title, next_action = ADMIN_EXPLANATIONS.get(
                effective_code,
                (
                    f'Order requires administrator review ({str(effective_code).replace("_", " ")})',
                    TAX_REVIEW_ACTIONS.get(
                        effective_code,
                        'Ask an administrator to inspect the order admission diagnostics and resolve the underlying blocker.',
                    ),
                ),
            )
            explanation = stop_msg or title
            summary = f'{explanation} Next step: {next_action}'
            blocker = {
                'code': effective_code,
                'category': 'administrator_review',
                'title': title,
                'question': None,
                'explanation': explanation,
                'next_action': next_action,
                'policy': None,
                'required_evidence': ['Administrator investigation and policy/data resolution'],
                'proposed_accounting_consequences': ['No accounting or inventory changes occur until resolved'],
                'authorization': {
                    'required_roles': ['administrator'],
                    'actor': actor_norm,
                    'actor_roles': actor_roles,
                    'actor_authorized': False,
                    'denial_reason': 'This exception cannot be overridden with a guided operator decision.',
                },
                'allowed_decisions': [],
            }

    report.update(
        operational_state=op_state,
        operational_label=('Awaiting cash payment' if cash_due and op_state == 'processing'
                           else OPERATIONAL_LABELS[op_state]),
        summary=summary,
        order_identity=order_identity,
        amounts=amounts,
        blocker=blocker,
        active_decision=active_decision,
        decision_history=history[:5],
    )
    return report


def sign_decision_attestation(decision_record, secret):
    """Create a canonical HMAC-SHA256 signed attestation for worker -> ERPNext transport."""
    if not isinstance(secret, str) or len(secret) < 32:
        raise ValueError('Decision signing key unavailable')
    payload = {
        'version': 1,
        'decision_id': str(decision_record['decision_id']),
        'provider': decision_record['provider'],
        'site_key': decision_record['site_key'],
        'external_order_id': str(decision_record['external_order_id']),
        'revision': int(decision_record['revision']),
        'event_id': decision_record['event_id'],
        'commercial_sha256': decision_record.get('commercial_sha256'),
        'decision': decision_record['decision'],
        'treatment': decision_record['treatment'],
        'policy_id': decision_record['policy_id'],
        'policy_version': int(decision_record['policy_version']),
        'policy_reference': decision_record['policy_reference'],
        'actor': decision_record['actor'],
        'reason': decision_record['reason'],
        'supporting_reference': decision_record.get('supporting_reference') or '',
        'decided_at': str(decision_record['decided_at']),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()
    signature = hmac.digest(secret.encode(), encoded, 'sha256').hex()
    return {'decision': payload, 'signature': signature}


def verify_decision_attestation(envelope, secret):
    """Verify an HMAC-SHA256 signed operator decision envelope."""
    if not isinstance(secret, str) or len(secret) < 32:
        raise ValueError('Decision signing key unavailable')
    if not isinstance(envelope, dict) or not isinstance(envelope.get('decision'), dict):
        raise ValueError('Signed operator decision envelope required')
    payload = envelope['decision']
    signature = envelope.get('signature')
    if not isinstance(signature, str):
        raise ValueError('Decision signature required')
    encoded = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()
    expected = hmac.digest(secret.encode(), encoded, 'sha256').hex()
    if not hmac.compare_digest(expected, signature):
        raise ValueError('Invalid operator decision signature')
    return payload
