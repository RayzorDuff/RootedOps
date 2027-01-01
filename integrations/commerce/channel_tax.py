"""Bind Woo checkout allocations to a reviewed channel configuration."""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import os
import re

from destination_jurisdiction import METADATA_KEY, address_identity, policy_digest, read_evidence
from nexus_monitor import US_DESTINATIONS
from checkout_co_gis import ENRICHED_COMPONENT_FIELDS, dynamic_enabled, with_item_reviews

from draft_mapping import cents
from orders import OrderReview

MERCHANT_TAX = {
    'calculator': 'channel', 'collector': 'merchant', 'holder': 'merchant',
    'remitter': 'merchant', 'settlement_recipient': 'merchant',
    'tax_in_settlement': True,
}
NO_COLLECTION = dict(MERCHANT_TAX, collector='none', holder='none', remitter='none',
                     tax_in_settlement=False)


def ordinary_domestic(address):
    return (address['country'] == 'US' and address['state'] in US_DESTINATIONS
            and re.fullmatch(r'[0-9]{5}(?:-[0-9]{4})?', address['postcode']))


def zero_consideration(order):
    return (not cents(order['shipping_total']) and bool(order['line_items'])
            and not any(cents(row['total']) for row in order['line_items']))


def _normalize_coupon_code(code):
    if not isinstance(code, str):
        return None
    normalized = code.strip().lower()
    if not normalized or len(normalized) > 256:
        return None
    return normalized


def _native_coupon_rules(policy):
    blocked_raw = policy.get('blocked_coupons', [])
    funding_raw = policy.get('coupon_funding', {})
    if not isinstance(blocked_raw, list) or not isinstance(funding_raw, dict):
        raise OrderReview('channel_tax_configuration_review')
    blocked = set()
    for code in blocked_raw:
        norm = _normalize_coupon_code(code)
        if norm is None:
            raise OrderReview('channel_tax_configuration_review')
        blocked.add(norm)
    funding = {}
    for code, source in funding_raw.items():
        norm = _normalize_coupon_code(code)
        if norm is None:
            raise OrderReview('channel_tax_configuration_review')
        if norm in funding and funding[norm] != source:
            funding[norm] = '__conflict__'
        else:
            funding[norm] = source
    return blocked, funding


SAFE_SCHEMA_KEYS = frozenset({
    'evidence_id', 'valid_from', 'valid_through', 'shipping_methods', 'rounding',
    'retail_delivery_fee', 'source_references', 'rates', 'classes', 'dynamic_classes',
    'item_classes', 'co_gis', 'pickup', 'origin', 'merchant_id', 'policy_id', 'site_key',
})


def _channel_diagnostic_reason(exc):
    reason = getattr(exc, 'reason', None)
    if isinstance(reason, str) and reason:
        return reason
    if isinstance(exc, KeyError):
        key = exc.args[0] if exc.args else None
        if isinstance(key, str) and key in SAFE_SCHEMA_KEYS:
            return f'missing_{key}'
        return 'missing_required_field'
    if isinstance(exc, ArithmeticError):
        return 'invalid_decimal_amount'
    if isinstance(exc, (TypeError, AttributeError)):
        return 'invalid_payload_shape'
    return 'channel_validation_error'


def woo_evidence(order, event, policy, *, issuing=False, dynamic=None, item_tax=None,
                 co_gis_rate_ids=None, co_gis_admin=None, shipping_exception_method=None):
    """Use signed checkout amounts and match rate IDs, never derive a tax charge."""
    try:
        return _woo_evidence(
            order, event, policy, issuing=issuing, dynamic=dynamic, item_tax=item_tax,
            co_gis_rate_ids=co_gis_rate_ids, co_gis_admin=co_gis_admin,
            shipping_exception_method=shipping_exception_method,
        )
    except OrderReview:
        raise
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError) as exc:
        code = getattr(exc, 'error_code', None)
        raise OrderReview(
            code if isinstance(code, str) and code else 'channel_tax_review',
            reason=_channel_diagnostic_reason(exc),
        ) from exc


def _woo_evidence(order, event, policy, *, issuing, dynamic, item_tax=None,
                  co_gis_rate_ids=None, co_gis_admin=None, shipping_exception_method=None):
    if (policy['version'] not in (1, 2) or policy['enabled'] is not True
            or policy['site_key'] != event['site_key']
            or not policy['policy_id'] or event['currency'] != 'USD'
            or order['prices_include_tax'] is not False):
        raise OrderReview('channel_tax_configuration_review')
    shipping = order['shipping_lines']
    if policy['address_basis'] != 'shipping' or len(shipping) != 1:
        raise OrderReview('tax_sourcing_method_review')
    if order.get('fee_lines'):
        raise OrderReview('tax_delivery_fee_review')
    day = event['commercial']['order_date']
    if not policy['valid_from'] <= day <= (day if policy['valid_through'] is None else policy['valid_through']):
        raise OrderReview('tax_policy_expired_review')
    method = shipping[0]['method_id']
    pickup = method in ('local_pickup', 'pickup_location')
    if policy['version'] == 2:
        method = f"{method}:{shipping[0].get('instance_id', '')}"
    scoped = policy['version'] == 2 and policy.get('prepayment_required') is True
    if pickup and (not scoped or cents(shipping[0]['total'])):
        raise OrderReview('tax_sourcing_method_review')
    if scoped and not issuing:
        from checkout_tax import recorded_item_tax
        item_tax = recorded_item_tax(order)
    # Rules and the policy digest stay those of the reviewed policy.
    classified = with_item_reviews(policy, item_tax)
    try:
        address, address_ref = address_identity(policy['pickup'][method]['origin'] if pickup else order['shipping'])
    except (ValueError, TypeError, AttributeError, KeyError) as exc:
        raise OrderReview('destination_jurisdiction_review') from exc
    resolutions = [row['value'] for row in order.get('meta_data', []) if row['key'] == METADATA_KEY]
    resolution = None
    no_collection = None
    zero_scope = None
    if (scoped and policy.get('co_gis') and (address['country'], address['state']) == ('US', 'CO')
            and (policy['pickup'][method].get('co_gis') is True if pickup else
                 not (zero_consideration(order) and 'CO' in policy.get('zero_consideration', {})))):
        from checkout_co_gis import effective_rule, extract_rate_bindings
        if not issuing:
            from checkout_tax import META
            raw, = [row['value'] for row in order.get('meta_data', []) if row['key'] == META]
            envelope = json.loads(raw)
            dynamic = envelope['co_gis']
            co_gis_rate_ids = envelope.get('co_gis_rate_ids')
            co_gis_admin = envelope.get('co_gis_admin')
        items = {row['line_id']: row['erp_item_code'] for row in event['lines']}
        required = {items[str(row['id'])] for row in order['line_items'] if cents(row['total'])}
        paid_freight = bool(cents(shipping[0]['total']))
        if issuing and co_gis_rate_ids is None and dynamic_enabled(classified):
            co_gis_rate_ids = extract_rate_bindings(
                classified, dynamic, address_ref, day, method, required, paid_freight, order['tax_lines'],
                admin_evidence=co_gis_admin,
            )
        effective_bindings = (
            co_gis_rate_ids if co_gis_rate_ids is not None
            else ({} if dynamic_enabled(classified) else None)
        )
        rule = effective_rule(
            classified, dynamic, address_ref, day, method, required, paid_freight,
            rate_bindings=effective_bindings, admin_evidence=co_gis_admin,
        )
    elif pickup:
        rule = policy['pickup'][method]
        if (address['country'], address['state']) != ('US', 'CO'):
            raise OrderReview('tax_sourcing_method_review')
    elif (scoped and ordinary_domestic(address) and address['state'] != 'AK' and zero_consideration(order)
          and address['state'] in policy.get('zero_consideration', {})):
        zero_scope = address['state']
        rule = policy['zero_consideration'][zero_scope]
        if not rule.get('review_reference') or rule.get('rates'):
            raise OrderReview('channel_tax_configuration_review')
    elif (scoped and ordinary_domestic(address)
          and address['state'] not in ('AK', 'CO')
          and address['state'] in policy.get('no_collection', {})):
        rule = policy['no_collection'][address['state']]
        if (rule.get('determination') != 'reviewed_no_obligation'
                or not rule.get('review_reference') or rule.get('rates')
                or rule.get('covers_local_obligations') is not True):
            raise OrderReview('channel_tax_configuration_review')
        no_collection = address['state']
    elif resolutions and policy.get('gift_only') is not True:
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
    if not rule['valid_from'] <= day <= (day if rule['valid_through'] is None else rule['valid_through']):
        raise OrderReview('tax_policy_expired_review')
    if method not in rule['shipping_methods'] and method != shipping_exception_method:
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
        tax_class = classified['item_classes'].get(item) if kind == 'merchandise' else 'shipping'
        if kind == 'merchandise' and tax_class not in ('grocery_food', 'cultivation_supply', 'other_reviewed'):
            raise OrderReview('tax_classification_review')
        net = cents(row['total'])
        subtotal = cents(row['subtotal']) if kind == 'merchandise' else net
        freight_policy = rule.get('freight_policy') if scoped and kind == 'shipping' and net else None
        if kind == 'shipping' and (not item or net and policy['version'] == 2
                                   and no_collection is None and not freight_policy
                                   and not rule.get('freight_review_reference')):
            raise OrderReview('tax_shipping_policy_review')
        if not net:
            approved = {'rate_ids': [], 'zero_reason': 'zero_net_amount'}
        elif no_collection:
            approved = {'rate_ids': [], 'zero_reason': 'no_collection_obligation'}
        elif freight_policy:
            shared = policy['freight_policies'][freight_policy]
            if (shared['treatment'] != 'optional_separately_stated_exempt'
                    or not resolution or resolution['profile'] not in shared['profiles']
                    or method not in shared['methods'] or not shared['pickup_offer_reference']
                    or not shared['authority_reference'] or tax_class in rule['classes']):
                raise OrderReview('tax_shipping_policy_review')
            approved = {'rate_ids': [], 'zero_reason': 'optional_separately_stated_freight'}
        else:
            approved = (rule['dynamic_classes'].get(item) if dynamic is not None and kind == 'merchandise'
                        else rule['classes'].get(tax_class))
        if approved is None:
            raise OrderReview('tax_classification_review', reason='class_missing_in_tax_policy')
        allocations = {}
        for part in row['taxes']:
            rate = str(part['id'])
            amount = Decimal(str(part['total']))
            if not amount.is_finite() or amount < 0:
                raise ValueError('Invalid tax allocation')
            if (gift or not net or no_collection) and not amount:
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
        if scoped:
            lines[-1]['tax_outcome'] = ('zero_taxable_base' if not net else 'no_collection' if no_collection
                                       else 'positive_tax' if cents(row['total_tax'])
                                       else 'rounded_zero' if approved['rate_ids'] else 'exempt')
    approved_jurisdictions = set(resolution['profile'].split('|')) if resolution else None
    components = []
    seen = set()
    for row in order['tax_lines']:
        rate = str(row['rate_id'])
        if (rate not in totals['merchandise'] and rate not in totals['shipping']
                and all(cents(row[key]) == 0 for key in ('tax_total', 'shipping_tax_total'))):
            continue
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
        if dynamic is not None and (
                Decimal(str(row.get('rate_percent'))) != Decimal(mapping['rate_percent'])
                or row.get('label') != mapping['native_label'] or row.get('compound') is not False):
            raise OrderReview('tax_rate_review')
        merchandise, freight = cents(row['tax_total']), cents(row['shipping_tax_total'])
        if (merchandise != totals['merchandise'][rate].quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
                or freight != totals['shipping'][rate].quantize(Decimal('.01'), rounding=ROUND_HALF_UP)):
            raise OrderReview('tax_checkout_mismatch_review')
        if policy['version'] == 2 and any(
                observed != calculated[kind][rate].quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
                for kind, observed in (('merchandise', merchandise), ('shipping', freight))):
            raise OrderReview('tax_checkout_mismatch_review')
        component = dict(rate_id=rate, level=mapping['level'], authority=mapping['authority'],
                         jurisdiction_id=mapping['jurisdiction_id'], account_head=mapping['account_head'],
                         merchandise_tax=str(merchandise), shipping_tax=str(freight),
                         tax_amount=str(merchandise + freight))
        if rule.get('dynamic_jurisdictions_active') is True:
            for field in ENRICHED_COMPONENT_FIELDS:
                component[field] = mapping[field]
        components.append(component)
    if (seen != set(totals['merchandise']) | set(totals['shipping'])
            or sum(Decimal(row['merchandise_tax']) for row in components) != cents(order['cart_tax'])
            or sum(Decimal(row['shipping_tax']) for row in components) != cents(order['shipping_tax'])):
        raise OrderReview('tax_checkout_mismatch_review')
    native_coupons = policy.get('native_woo_coupons', False)
    if type(native_coupons) is not bool:
        raise OrderReview('channel_tax_configuration_review')
    if native_coupons:
        blocked, funding = _native_coupon_rules(policy)
        coupons = order['coupon_lines']
        if not isinstance(coupons, list):
            raise OrderReview('promotion_policy_review')
        discount_total = cents(order['discount_total'])
        discount_tax = cents(order['discount_tax'])
        if discount_total and not coupons:
            raise OrderReview('promotion_policy_review')
        seen_codes = set()
        for row in coupons:
            if not isinstance(row, dict):
                raise OrderReview('promotion_policy_review')
            code = _normalize_coupon_code(row.get('code'))
            if code is None or code in seen_codes or code in blocked:
                raise OrderReview('promotion_policy_review')
            if code in funding and funding[code] != 'seller':
                raise OrderReview('promotion_policy_review')
            seen_codes.add(code)
        if (sum(cents(row['discount']) for row in coupons) != discount_total
                or sum(cents(row['discount_tax']) for row in coupons) != discount_tax):
            raise OrderReview('promotion_policy_review')
    elif scoped or cents(order['discount_total']):
        coupons = order['coupon_lines']
        if ((cents(order['discount_total']) and not coupons)
                or any(row['code'] not in policy['approved_coupons'] for row in coupons)
                or scoped and len({row['code'] for row in coupons}) != len(coupons)
                or scoped and any(policy.get('coupon_funding', {}).get(row['code']) != 'seller'
                                  for row in coupons)
                or sum(cents(row['discount']) for row in coupons) != cents(order['discount_total'])
                or sum(cents(row['discount_tax']) for row in coupons) != cents(order['discount_tax'])):
            raise OrderReview('promotion_policy_review')
    evidence_id = rule.get('evidence_id')
    if not isinstance(evidence_id, str) or not evidence_id.strip():
        raise OrderReview('channel_tax_configuration_review', reason='missing_evidence_id')
    packet = dict(schema_version=2, provider='woocommerce', site_key=event['site_key'],
                  source_order=event['external_order_id'], revision=event['revision'],
                  source_event=event['event_id'], policy_id=policy['policy_id'],
                  policy_sha256=policy_digest(policy),
                  currency=event['currency'], channel='pickup' if pickup else 'shipping',
                  location_ref=event['commercial']['destination'],
                  address_ref=address_ref, jurisdiction_evidence=evidence_id,
                  responsibility=NO_COLLECTION if no_collection else MERCHANT_TAX,
                  lines=lines, components=components, tax_total=str(cents(order['total_tax'])),
                  calculated_total=event['total'], payment_reference=event['processor_payment_id'],
                  # A cash receipt is separate evidence. It must not change the reviewed tax basis.
                  paid_at_gmt=None if event.get('payment_processor') == 'cash' else order.get('date_paid_gmt'),
                  promotion_codes=sorted(row['code'] for row in order['coupon_lines']),
                  promotion_digest=event.get('commercial_sha256'))
    if policy['version'] == 2:
        packet['shipping_method'] = method
    if resolution is not None:
        packet.update(resolution=resolution, jurisdiction_profile=resolution['profile'])
    if dynamic is not None:
        packet['co_gis'] = dynamic
    if co_gis_rate_ids:
        packet['co_gis_rate_ids'] = co_gis_rate_ids
    if co_gis_admin is not None:
        packet['co_gis_admin'] = co_gis_admin
    if item_tax:
        packet['item_tax'] = item_tax
    if no_collection:
        packet.update(collection_status='no_collection', nexus_state=no_collection)
    if zero_scope:
        packet.update(collection_status='not_applicable', zero_consideration_state=zero_scope)
    if scoped:
        packet['merchant_id'] = policy['merchant_id']
        packet['rounding'] = rounding
        packet['fee_disposition'] = fee['disposition']
        if not issuing:
            from checkout_tax import verify_order_proof
            packet['prepayment'] = verify_order_proof(order, packet)
    packet['quote_id'] = hashlib.sha256(json.dumps(packet, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return packet
