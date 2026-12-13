"""Bind Woo checkout allocations to a reviewed channel configuration."""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import os

from destination_jurisdiction import METADATA_KEY, address_identity, policy_digest, read_evidence

from draft_mapping import cents
from orders import OrderReview

MERCHANT_TAX = {
    'calculator': 'channel', 'collector': 'merchant', 'holder': 'merchant',
    'remitter': 'merchant', 'settlement_recipient': 'merchant',
    'tax_in_settlement': True,
}


def woo_evidence(order, event, policy):
    """Use signed checkout amounts and match rate IDs, never derive a tax charge."""
    try:
        return _woo_evidence(order, event, policy)
    except OrderReview:
        raise
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError) as exc:
        raise OrderReview('channel_tax_review') from exc


def _woo_evidence(order, event, policy):
    if (policy['version'] not in (1, 2) or policy['enabled'] is not True
            or policy['site_key'] != event['site_key']
            or not policy['policy_id'] or event['currency'] != 'USD'
            or order['prices_include_tax'] is not False):
        raise OrderReview('channel_tax_configuration_review')
    shipping = order['shipping_lines']
    if (policy['address_basis'] != 'shipping' or len(shipping) != 1
            or shipping[0]['method_id'] in ('local_pickup', 'pickup_location')):
        raise OrderReview('tax_sourcing_method_review')
    if order.get('fee_lines'):
        raise OrderReview('tax_delivery_fee_review')
    day = event['commercial']['order_date']
    if not policy['valid_from'] <= day <= policy['valid_through']:
        raise OrderReview('tax_policy_expired_review')
    try:
        address, address_ref = address_identity(order['shipping'])
    except (ValueError, TypeError, AttributeError, KeyError) as exc:
        raise OrderReview('destination_jurisdiction_review') from exc
    resolutions = [row['value'] for row in order.get('meta_data', []) if row['key'] == METADATA_KEY]
    resolution = None
    if resolutions and policy.get('gift_only') is not True:
        try:
            raw, = resolutions
            rule, resolution = read_evidence(raw, policy, address, address_ref, day,
                                             os.environ.get('COMMERCE_JURISDICTION_EVIDENCE_KEY'))
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise OrderReview('destination_jurisdiction_review') from exc
    else:
        rule = policy.get('destinations', {}).get(address_ref)
        if rule is None:
            raise OrderReview('destination_jurisdiction_review')
    if not rule['valid_from'] <= day <= rule['valid_through']:
        raise OrderReview('tax_policy_expired_review')
    method = shipping[0]['method_id']
    if policy['version'] == 2:
        method = f"{method}:{shipping[0].get('instance_id', '')}"
    if method not in rule['shipping_methods']:
        raise OrderReview('tax_sourcing_method_review')
    rounding = rule.get('rounding')
    if policy['version'] == 2:
        fee = rule.get('retail_delivery_fee', {})
        if fee.get('disposition') != 'not_due' or not fee.get('review_reference'):
            raise OrderReview('tax_delivery_fee_review')
        if (rounding not in ('line', 'subtotal')
                or not isinstance(rule.get('source_references'), list) or not rule['source_references']):
            raise OrderReview('channel_tax_configuration_review')
    if event['refunds']:
        raise ValueError('Refund requires review')
    gift = policy.get('gift_only') is True
    if gift and (event.get('payment_processor') != 'no_payment_required'
                 or any(cents(order[key]) for key in ('total', 'shipping_total', 'total_tax'))):
        raise OrderReview('owner_distribution_review')
    mapped = {row['line_id']: row for row in event['lines']}
    totals = {'merchandise': defaultdict(Decimal), 'shipping': defaultdict(Decimal)}
    calculated = {'merchandise': defaultdict(Decimal), 'shipping': defaultdict(Decimal)}
    lines = []
    rows = [('merchandise', row) for row in order['line_items']] + [('shipping', shipping[0])]
    for kind, row in rows:
        line_id = str(row['id'])
        item = mapped[line_id]['erp_item_code'] if kind == 'merchandise' else policy.get('shipping_item')
        tax_class = policy['item_classes'].get(item) if kind == 'merchandise' else 'shipping'
        if kind == 'merchandise' and tax_class not in ('grocery_food', 'cultivation_supply', 'other_reviewed'):
            raise OrderReview('tax_classification_review')
        if kind == 'shipping' and (not item or tax_class not in rule['classes']
                                   or policy['version'] == 2 and not rule.get('freight_review_reference')):
            raise OrderReview('tax_shipping_policy_review')
        approved = rule['classes'].get(tax_class)
        if approved is None:
            raise OrderReview('tax_classification_review')
        net = cents(row['total'])
        subtotal = cents(row['subtotal']) if kind == 'merchandise' else net
        allocations = {}
        for part in row['taxes']:
            rate = str(part['id'])
            amount = Decimal(str(part['total']))
            if not amount.is_finite() or amount < 0:
                raise ValueError('Invalid tax allocation')
            if gift and not amount:
                continue
            if rate in allocations or rate not in approved['rate_ids']:
                raise OrderReview('tax_rate_review')
            mapping = rule['rates'].get(rate)
            if not mapping:
                raise OrderReview('tax_rate_review')
            if policy['version'] == 2:
                percent = Decimal(str(mapping.get('rate_percent', 'NaN')))
                if not percent.is_finite() or not 0 <= percent <= 100:
                    raise OrderReview('tax_rate_review')
                expected = net * percent / 100
                rounded = expected.quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
                if amount.quantize(Decimal('.01'), rounding=ROUND_HALF_UP) != rounded:
                    raise OrderReview('tax_checkout_mismatch_review')
                calculated[kind][rate] += rounded if rounding == 'line' else expected
            allocations[rate] = str(amount)
            totals[kind][rate] += amount
        if sum(map(Decimal, allocations.values()), Decimal(0)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP) != cents(row['total_tax']):
            raise OrderReview('tax_checkout_mismatch_review')
        zero_reason = approved.get('zero_reason') if net else 'zero_net_amount'
        if net and set(allocations) != set(approved['rate_ids']):
            raise OrderReview('tax_rate_review')
        if not any(map(Decimal, allocations.values())) and not zero_reason:
            raise ValueError('Zero tax requires reviewed evidence')
        lines.append(dict(kind=kind, line_id=line_id, item_code=item, tax_class=tax_class,
                          quantity=mapped[line_id]['quantity'] if kind == 'merchandise' else 1,
                          subtotal=str(subtotal), line_total=str(net), tax=str(cents(row['total_tax'])),
                          rate_allocations=allocations, zero_reason=zero_reason))
    approved_jurisdictions = set(resolution['profile'].split('|')) if resolution else None
    components = []
    seen = set()
    for row in order['tax_lines']:
        if gift and all(Decimal(str(row[key])) == 0 for key in ('tax_total', 'shipping_tax_total')):
            continue
        rate = str(row['rate_id'])
        if rate in seen:
            raise ValueError('Duplicate Woo order tax rate')
        seen.add(rate)
        mapping = rule['rates'].get(rate)
        if not mapping:
            raise OrderReview('tax_rate_review')
        if mapping['level'] not in ('state', 'county', 'municipal', 'special_district'):
            raise ValueError('Unsupported jurisdiction level')
        if approved_jurisdictions is not None and (
                f"{mapping['level']}:{mapping['jurisdiction_id']}" not in approved_jurisdictions):
            raise OrderReview('tax_rate_review')
        merchandise, freight = cents(row['tax_total']), cents(row['shipping_tax_total'])
        if (merchandise != totals['merchandise'][rate].quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
                or freight != totals['shipping'][rate].quantize(Decimal('.01'), rounding=ROUND_HALF_UP)):
            raise OrderReview('tax_checkout_mismatch_review')
        if policy['version'] == 2 and any(
                observed != calculated[kind][rate].quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
                for kind, observed in (('merchandise', merchandise), ('shipping', freight))):
            raise OrderReview('tax_checkout_mismatch_review')
        components.append(dict(rate_id=rate, level=mapping['level'], authority=mapping['authority'],
                               jurisdiction_id=mapping['jurisdiction_id'], account_head=mapping['account_head'],
                               merchandise_tax=str(merchandise), shipping_tax=str(freight),
                               tax_amount=str(merchandise + freight)))
    if (seen != set(totals['merchandise']) | set(totals['shipping'])
            or sum(Decimal(row['merchandise_tax']) for row in components) != cents(order['cart_tax'])
            or sum(Decimal(row['shipping_tax']) for row in components) != cents(order['shipping_tax'])):
        raise OrderReview('tax_checkout_mismatch_review')
    if cents(order['discount_total']):
        coupons = order['coupon_lines']
        if (not coupons or any(row['code'] not in policy['approved_coupons'] for row in coupons)
                or sum(cents(row['discount']) for row in coupons) != cents(order['discount_total'])
                or sum(cents(row['discount_tax']) for row in coupons) != cents(order['discount_tax'])):
            raise OrderReview('promotion_policy_review')
    packet = dict(schema_version=2, provider='woocommerce', site_key=event['site_key'],
                  source_order=event['external_order_id'], revision=event['revision'],
                  source_event=event['event_id'], policy_id=policy['policy_id'],
                  policy_sha256=policy_digest(policy),
                  currency=event['currency'], channel='shipping', location_ref=event['commercial']['destination'],
                  address_ref=address_ref, jurisdiction_evidence=rule['evidence_id'], responsibility=MERCHANT_TAX,
                  lines=lines, components=components, tax_total=str(cents(order['total_tax'])),
                  calculated_total=event['total'], payment_reference=event['processor_payment_id'],
                  paid_at_gmt=order.get('date_paid_gmt'),
                  promotion_codes=sorted(row['code'] for row in order['coupon_lines']),
                  promotion_digest=event.get('commercial_sha256'))
    if policy['version'] == 2:
        packet['shipping_method'] = method
    if resolution is not None:
        packet.update(resolution=resolution, jurisdiction_profile=resolution['profile'])
    packet['quote_id'] = hashlib.sha256(json.dumps(packet, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return packet
