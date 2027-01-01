"""Provider-neutral, fail-closed tax quote validation for commerce order drafts.

The provider resolves jurisdictions, taxable product classes, nexus and rates;
ERPNext validates monetary proof and posts explicitly reviewed tax rows.
No network calls, Tax Rules, tax-rate tables, filings or accounting writes.
"""
from collections import defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

CENT = Decimal("0.01")
ALLOWED_CHANNELS = {"market", "pickup", "delivery", "shipping"}
ALLOWED_CLASSES = {"grocery_food", "cultivation_supply", "other_reviewed"}
ALLOWED_COLLECTION = {"collect", "not_required", "pending"}


def _money(value):
    if isinstance(value, bool):
        raise ValueError("Boolean is not money")
    try:
        number = Decimal(str(value))
    except (ValueError, TypeError, InvalidOperation) as exc:
        raise ValueError("Invalid monetary value") from exc
    if not number.is_finite() or number < 0 or number != number.quantize(CENT):
        raise ValueError("Monetary values must be finite nonnegative cents")
    return number


def _decimal(value):
    if isinstance(value, bool):
        raise ValueError("Boolean is not numeric")
    try:
        number = Decimal(str(value))
    except (ValueError, TypeError, InvalidOperation) as exc:
        raise ValueError("Invalid decimal") from exc
    if not number.is_finite() or number < 0:
        raise ValueError("Finite nonnegative decimal required")
    return number


def _text(value, field):
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ValueError("Missing or invalid " + field)
    return value.strip()


def validate_quote(quote, order_lines, currency, total, *, shipping_item=None):
    """Return expected ERP 'Actual' tax rows, never a remittance or filing credit.

    v1 quote contract:
      schema_version, provider, quote_id, source_order, currency, channel,
      location_ref, jurisdiction_evidence, collection_status, lines, components,
      tax_total, calculated_total.

    Every component is tied to line_index, exact jurisdiction and ERP account,
    with explicit taxable_base, rate_percent, tax_amount and taxability reason.
    Item classifications are supplied by a reviewed SKU mapping, not inferred
    from product names. The provider's account selection MUST be independently
    checked against the trusted ERPNext liability-account policy by the caller.
    """
    if not isinstance(quote, dict) or quote.get("schema_version") != 1:
        raise ValueError("Tax quote schema_version=1 required")
    for name in ("provider", "quote_id", "source_order", "location_ref",
                 "jurisdiction_evidence"):
        _text(quote.get(name), name)
    if quote.get("currency") != currency or currency != "USD":
        raise ValueError("Tax quote currency mismatch")
    if quote.get("channel") not in ALLOWED_CHANNELS:
        raise ValueError("Unknown tax sourcing channel")
    collection = quote.get("collection_status")
    if collection not in ALLOWED_COLLECTION:
        raise ValueError("Unknown collection determination")
    if collection == "pending":
        raise ValueError("Unknown nexus/location/taxability: defer order staging")
    if "remittances" in quote or "payment_credit" in quote:
        raise ValueError("Tax payments belong to separate remittance accounting")
    if any(k in quote for k in ("default_rate", "origin_rate", "tax_included")):
        raise ValueError("Unsupported inferred/default tax calculation")
    lines = quote.get("lines")
    if not isinstance(lines, list) or len(lines) != len(order_lines) or not lines:
        raise ValueError("Tax quote lines differ from reviewed order lines")
    for index, (tax_line, order_line) in enumerate(zip(lines, order_lines)):
        if not isinstance(tax_line, dict) or tax_line.get("line_index") != index:
            raise ValueError("Stable tax line_index required")
        if _text(tax_line.get("item_code"), "item_code") != order_line["item_code"]:
            raise ValueError("Tax quote item identity mismatch")
        classes = {"shipping"} if order_line["item_code"] == shipping_item else ALLOWED_CLASSES
        if tax_line.get("tax_class") not in classes:
            raise ValueError("Unreviewed item tax class")
        if _decimal(tax_line.get("quantity")) != _decimal(order_line["qty"]):
            raise ValueError("Tax quote quantity mismatch")
        rate = _money(order_line["rate"])
        base = (_decimal(order_line["qty"]) * rate).quantize(CENT, rounding=ROUND_HALF_UP)
        if _money(tax_line.get("line_total")) != base:
            raise ValueError("Tax quote line total mismatch")
    components = quote.get("components")
    if not isinstance(components, list):
        raise ValueError("Explicit jurisdiction components required")
    freight_indices = {index for index, line in enumerate(lines) if line['tax_class'] == 'shipping'}
    per_account = defaultdict(lambda: Decimal("0"))
    seen = set()
    for part in components:
        if not isinstance(part, dict):
            raise ValueError("Malformed tax component")
        index = part.get("line_index")
        if type(index) is not int or not 0 <= index < len(lines):
            raise ValueError("Tax component must identify an order line")
        authority = _text(part.get("authority"), "authority")
        jurisdiction = _text(part.get("jurisdiction_id"), "jurisdiction_id")
        account = _text(part.get("account_head"), "account_head")
        _text(part.get("taxability"), "taxability")
        key = (index, jurisdiction, authority, account)
        if key in seen:
            raise ValueError("Duplicate jurisdiction/line tax component")
        seen.add(key)
        base = _money(part.get("taxable_base"))
        if base > _money(lines[index]["line_total"]):
            raise ValueError("Taxable base exceeds line amount")
        rate = _decimal(part.get("rate_percent"))
        if rate > 100:
            raise ValueError("Impossible percentage")
        amount = _money(part.get("tax_amount"))
        calculated = (base * rate / 100).quantize(CENT, rounding=ROUND_HALF_UP)
        if amount != calculated:
            raise ValueError("Jurisdiction tax component arithmetic mismatch")
        if collection == "not_required" and amount:
            raise ValueError("No-collection determination cannot charge tax")
        freight_indices.discard(index)
        per_account[account] += amount
    for index in freight_indices:
        _text(lines[index].get('zero_reason'), 'reviewed zero freight tax reason')
    tax_total = sum(per_account.values(), Decimal("0"))
    if tax_total != _money(quote.get("tax_total")):
        raise ValueError("Provider quote tax total mismatch")
    merchandise = sum(
        (_money(line["line_total"]) for line in lines), Decimal("0"))
    if merchandise + tax_total != _money(quote.get("calculated_total")):
        raise ValueError("Tax quote gross total mismatch")
    if _money(total) != _money(quote["calculated_total"]):
        raise ValueError("Source order total differs from tax quote")
    if collection == "not_required" and components:
        if any(_money(x["taxable_base"]) for x in components):
            raise ValueError("No collection must not claim a taxable base")
    return [
        {"charge_type": "Actual", "account_head": account,
         "description": "Jurisdiction tax from reviewed provider quote",
         "tax_amount": str(amount)}
        for account, amount in sorted(per_account.items())
        if amount
    ]


def validate_erp_taxes(expected, draft_taxes):
    """Match the quote-derived tax liability without trusting external tax rows."""
    if not isinstance(draft_taxes, list):
        raise ValueError("Reviewed tax rows required")
    actual = defaultdict(lambda: Decimal("0"))
    for row in draft_taxes:
        if not isinstance(row, dict) or set(row) - {
            "charge_type", "account_head", "description", "tax_amount"
        } or row.get("charge_type") != "Actual":
            raise ValueError("Unsupported ERP actual-tax row")
        account = _text(row.get("account_head"), "ERP tax account")
        actual[account] += _money(row.get("tax_amount"))
    required = {x["account_head"]: _money(x["tax_amount"]) for x in expected}
    if {k: v for k, v in actual.items() if v} != required:
        raise ValueError("ERP tax rows must exactly match validated quote")
    if any(v == 0 for v in actual.values()):
        raise ValueError("Zero tax rows require explicit omission")
    return True


def channel_policy_for_quote(quote, current, retained):
    """Select only explicitly reviewed retained policy for ERP proof verification."""
    if not retained or current.get('prepayment_required') is not True:
        return current
    import hashlib
    import json

    key = quote.get('policy_sha256')
    current_key = hashlib.sha256(json.dumps(current, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    if key == current_key:
        return current
    policy = retained.get(key) or {}
    if (policy.get('prepayment_required') is not True or policy.get('site_key') != current.get('site_key')
            or policy.get('merchant_id') != current.get('merchant_id')
            or policy.get('gift_only') != current.get('gift_only')):
        raise ValueError('Unapproved retained commerce tax policy')
    # validate_channel_evidence independently verifies the exact policy digest and proof.
    return policy


def _normalize_coupon_code(code):
    if not isinstance(code, str):
        return None
    normalized = code.strip().lower()
    if not normalized or len(normalized) > 256:
        return None
    return normalized


def _validate_native_coupons(codes, policy):
    if not isinstance(codes, list):
        return False
    blocked_raw = policy.get('blocked_coupons', [])
    funding_raw = policy.get('coupon_funding', {})
    if not isinstance(blocked_raw, list) or not isinstance(funding_raw, dict):
        return False
    blocked = set()
    for item in blocked_raw:
        norm = _normalize_coupon_code(item)
        if norm is None:
            return False
        blocked.add(norm)
    funding = {}
    for item, source in funding_raw.items():
        norm = _normalize_coupon_code(item)
        if norm is None:
            return False
        if norm in funding and funding[norm] != source:
            funding[norm] = '__conflict__'
        else:
            funding[norm] = source
    seen = set()
    for raw_code in codes:
        norm = _normalize_coupon_code(raw_code)
        if norm is None or norm in seen or norm in blocked:
            return False
        if norm in funding and funding[norm] != 'seller':
            return False
        seen.add(norm)
    return True


def validate_channel_evidence(quote, event, values, policy, classes, *, checkout_key=None, shipping_exception_method=None):
    """Validate checkout proof, independent approved rules and native liabilities."""
    from datetime import datetime, timezone
    import hashlib
    import hmac
    import json
    import re

    def digest(data):
        return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest()

    day = values['transaction_date']
    policy_digest = hashlib.sha256(json.dumps(policy, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    native_coupons = policy.get('native_woo_coupons', False)
    if type(native_coupons) is not bool:
        raise ValueError('Channel tax evidence is outside the current ERP policy')
    if (quote.get('policy_sha256') != policy_digest or policy.get('version') not in (1, 2) or policy.get('enabled') is not True
            or quote.get('provider') != 'woocommerce' or quote.get('site_key') != event['site_key']
            or quote.get('source_order') != event['external_order_id']
            or quote.get('revision') != event['revision'] or quote.get('source_event') != event['event_id']
            or quote.get('policy_id') != policy.get('policy_id') or not quote.get('policy_id')
            or not policy['valid_from'] <= day <= (day if policy['valid_through'] is None else policy['valid_through'])
            or quote.get('currency') != values['currency'] or quote['currency'] != 'USD'
            or quote.get('payment_reference') != event.get('processor_payment_id')
            or quote.get('promotion_digest') != event.get('commercial_sha256')
            or quote.get('channel') not in ('shipping', 'pickup')):
        raise ValueError('Channel tax evidence is outside the current ERP policy')
    packet = {key: value for key, value in quote.items() if key != 'quote_id'}
    if quote.get('quote_id') != hashlib.sha256(json.dumps(packet, sort_keys=True,
            separators=(',', ':')).encode()).hexdigest():
        raise ValueError('Channel tax evidence identity mismatch')
    scoped = policy['version'] == 2 and policy.get('prepayment_required') is True
    resolution = quote.get('resolution')
    pickup = quote['channel'] == 'pickup'
    no_collection = quote.get('collection_status') == 'no_collection'
    zero_scope = quote.get('collection_status') == 'not_applicable'
    if scoped:
        if not isinstance(checkout_key, str) or len(checkout_key) < 32:
            raise ValueError('ERP checkout evidence key is unavailable')
        envelope = quote['prepayment']
        proof = envelope['proof']
        encoded = json.dumps(proof, sort_keys=True, separators=(',', ':')).encode()
        excluded = {'quote_id', 'prepayment', 'revision', 'source_event',
                    'payment_reference', 'paid_at_gmt', 'promotion_digest'}
        basis = {key: value for key, value in quote.items() if key not in excluded}
        if event.get('payment_processor') == 'cash':
            # The proof covers a sale that is still unpaid. Payment needs its own recorded cash receipt.
            timely = (proof['version'] == 2 and proof.get('tender') == 'cash'
                      and quote['paid_at_gmt'] is None and quote.get('payment_reference') is None)
        else:
            paid = int(datetime.fromisoformat(quote['paid_at_gmt']).replace(tzinfo=timezone.utc).timestamp())
            timely = (proof['version'] == 1 and 'tender' not in proof
                      and proof['issued_at'] <= paid <= proof['expires_at'])
        if (not hmac.compare_digest(envelope['signature'], hmac.digest(checkout_key.encode(), encoded, 'sha256').hex())
                or not timely or proof['site_key'] != event['site_key']
                or not policy.get('merchant_id') or proof['merchant_id'] != policy['merchant_id']
                or quote.get('merchant_id') != policy['merchant_id']
                or str(proof['order_id']) != event['external_order_id']
                or proof['policy_sha256'] != policy_digest or proof['determination_sha256'] != digest(basis)
                or not re.fullmatch(r'[a-f0-9]{64}', proof['snapshot_sha256'])
                or not 0 <= proof['expires_at'] - proof['issued_at'] <= 300
                or datetime.fromtimestamp(proof['issued_at'], timezone.utc).date().isoformat() != day
                or (not _validate_native_coupons(quote.get('promotion_codes'), policy)
                    if native_coupons
                    else any(policy.get('coupon_funding', {}).get(code) != 'seller'
                             for code in quote['promotion_codes']))):
            raise ValueError('ERP pre-payment proof differs from checkout determination')
    elif native_coupons and not _validate_native_coupons(quote.get('promotion_codes'), policy):
        raise ValueError('Channel tax coupon evidence is outside the current ERP policy')
    item_tax = quote.get('item_tax')
    if item_tax is not None:
        from .co_gis_policy import with_item_reviews

        # Signed with the checkout. The caller has compared each entry with its ERP review.
        if (not scoped or not item_tax or set(item_tax) - {row['erp_item_code'] for row in event['lines']}
                or any(classes.get(item) != row['commercial_class'] for item, row in item_tax.items())):
            raise ValueError('Checkout classification evidence differs from the order Items')
        policy = with_item_reviews(policy, item_tax)
    dynamic = quote.get('co_gis')
    co_gis_rate_ids = quote.get('co_gis_rate_ids')
    co_gis_admin = quote.get('co_gis_admin')
    if co_gis_rate_ids is not None and (dynamic is None or not isinstance(co_gis_rate_ids, dict) or not co_gis_rate_ids):
        raise ValueError('Dynamic rate bindings require non-empty Colorado GIS evidence')
    if co_gis_admin is not None and (dynamic is None or not isinstance(co_gis_admin, dict)):
        raise ValueError('Colorado administration evidence requires Colorado GIS evidence')
    if dynamic is not None:
        from .co_gis_policy import ENRICHED_COMPONENT_FIELDS, dynamic_enabled, effective_rule

        if not scoped or no_collection or zero_scope or resolution or not policy.get('co_gis'):
            raise ValueError('Invalid dynamic Colorado evidence scope')
        if pickup:
            scope = policy['pickup'][quote['shipping_method']]
            origin = scope['origin']
            address = [origin.get(key, '').strip().upper() for key in
                       ('country', 'state', 'postcode', 'city', 'address_1', 'address_2')]
            if (scope.get('co_gis') is not True or address[:2] != ['US', 'CO']
                    or quote['address_ref'] != hashlib.sha256(json.dumps(address).encode()).hexdigest()
                    or _money(event['commercial']['shipping'])):
                raise ValueError('Dynamic pickup differs from approved origin')
        required = {row['erp_item_code'] for row in event['lines']
                    if _money(event['commercial']['line_totals'][row['line_id']])}
        effective_bindings = (
            co_gis_rate_ids if co_gis_rate_ids is not None
            else ({} if dynamic_enabled(policy) else None)
        )
        rule = effective_rule(policy, dynamic, quote['address_ref'], day, quote['shipping_method'],
                              required, bool(_money(event['commercial']['shipping'])),
                              rate_bindings=effective_bindings, admin_evidence=co_gis_admin)
    elif pickup:
        if not scoped or no_collection or zero_scope or resolution or _money(event['commercial']['shipping']):
            raise ValueError('Pickup requires separately approved source policy')
        rule = policy['pickup'][quote['shipping_method']]
        origin = rule['origin']
        address = [origin.get(key, '').strip().upper() for key in
                   ('country', 'state', 'postcode', 'city', 'address_1', 'address_2')]
        if address[:2] != ['US', 'CO'] or quote['address_ref'] != hashlib.sha256(json.dumps(address).encode()).hexdigest():
            raise ValueError('Pickup evidence differs from approved origin')
    elif no_collection:
        if not scoped or resolution or quote['nexus_state'] in ('CO', 'AK'):
            raise ValueError('No-collection evidence requires approved domestic state scope')
        rule = policy['no_collection'][quote['nexus_state']]
        if (rule.get('determination') != 'reviewed_no_obligation' or not rule.get('review_reference')
                or rule.get('rates') or rule.get('covers_local_obligations') is not True
                or quote['components'] or _money(quote['tax_total'])):
            raise ValueError('No-collection evidence differs from approved nexus decision')
    elif zero_scope:
        if (not scoped or resolution or quote['zero_consideration_state'] == 'AK'
                or _money(event['total']) or _money(event['commercial']['shipping'])
                or any(_money(total) for total in event['commercial']['line_totals'].values())
                or quote['components']):
            raise ValueError('Zero consideration policy requires full zero consideration')
        rule = policy['zero_consideration'][quote['zero_consideration_state']]
        if not rule.get('review_reference') or rule.get('rates'):
            raise ValueError('Zero consideration decision lacks reviewed scope')
    elif resolution is None:
        rule = policy['destinations'][quote['address_ref']]
    else:
        config = policy['address_resolution']
        rule = config['profiles'][quote['jurisdiction_profile']]
        if (config['enabled'] is not True or resolution.get('version') != 1
                or (policy['version'] == 2 and resolution.get('policy_sha256') != policy_digest)
                or resolution.get('profile') != quote['jurisdiction_profile']
                or resolution.get('site_key') != event['site_key'] or resolution.get('policy_id') != policy['policy_id']
                or resolution.get('address_ref') != quote['address_ref'] or resolution.get('day') != day
                or resolution.get('provider') != config['provider'] or resolution.get('dataset') not in config['datasets']
                or (resolution.get('country'), resolution.get('state')) != (rule['country'], rule['state'])):
            raise ValueError('Destination resolution differs from the approved ERP profile')
        _text(resolution.get('record_id'), 'resolver record')
    party = 'none' if no_collection else 'merchant'
    responsibility = dict(calculator='channel', collector=party, holder=party,
                          remitter=party, settlement_recipient='merchant', tax_in_settlement=not no_collection)
    evidence_id = rule.get('evidence_id')
    if (not isinstance(evidence_id, str) or not evidence_id.strip()
            or quote.get('jurisdiction_evidence') != evidence_id
            or not rule['valid_from'] <= day <= (day if rule['valid_through'] is None else rule['valid_through'])
            or quote.get('responsibility') != responsibility):
        raise ValueError('Unapproved jurisdiction or tax responsibility')
    rounding = rule.get('rounding')
    if policy['version'] == 2:
        fee = rule.get('retail_delivery_fee', {})
        if (rounding not in ('line', 'subtotal') or fee.get('disposition') != 'not_due' or not fee.get('review_reference')
                or not isinstance(rule.get('source_references'), list) or not rule['source_references']
                or (quote.get('shipping_method') not in rule['shipping_methods']
                    and quote.get('shipping_method') != shipping_exception_method)):
            raise ValueError('Missing approved tax, freight or retail delivery fee policy')
        if scoped and (quote['rounding'] != rounding or quote['fee_disposition'] != fee['disposition']):
            raise ValueError('Checkout fee and rounding evidence differ from ERP policy')
    totals = {'merchandise': defaultdict(Decimal), 'shipping': defaultdict(Decimal)}
    calculated = {'merchandise': defaultdict(Decimal), 'shipping': defaultdict(Decimal)}
    expected_items = defaultdict(lambda: [Decimal(0), Decimal(0)])
    signed_lines = {line['line_id']: line for line in event['lines']}
    seen_lines = set()
    for line in quote['lines']:
        kind, item = line['kind'], line['item_code']
        line_id = (kind, _text(line['line_id'], 'line ID'))
        if kind not in totals or line_id in seen_lines:
            raise ValueError('Invalid or duplicate channel tax line')
        seen_lines.add(line_id)
        qty, net = _decimal(line['quantity']), _money(line['line_total'])
        if kind == 'merchandise':
            signed = signed_lines[line_id[1]]
            tax_class = classes.get(item)
            if (tax_class not in ALLOWED_CLASSES or item != signed['erp_item_code'] or qty != signed['quantity']
                    or net != _money(event['commercial']['line_totals'][line_id[1]])):
                raise ValueError('Tax line differs from signed merchandise and ERP class')
        else:
            tax_class = 'shipping'
            if (qty != 1 or item != policy['shipping_item']
                    or (net and classes.get(item) != tax_class) or net != _money(event['commercial']['shipping'])
                    or sum(kind == key[0] for key in seen_lines) != 1):
                raise ValueError('Shipping evidence differs from signed shipping')
        if line['tax_class'] != tax_class or qty <= 0 or _money(line['subtotal']) < net:
            raise ValueError('Invalid approved channel product class or amount')
        allocations = {rate: _decimal(amount) for rate, amount in line['rate_allocations'].items()}
        if not net:
            # Historical zero rows may carry zero-valued Woo rate allocations.
            if any(allocations.values()) or line.get('zero_reason') != 'zero_net_amount':
                raise ValueError('Zero taxable base cannot carry nonzero tax')
            rule_class = {'rate_ids': allocations, 'zero_reason': 'zero_net_amount'}
        elif no_collection:
            rule_class = {'rate_ids': [], 'zero_reason': 'no_collection_obligation'}
        elif kind == 'shipping' and scoped and rule.get('freight_policy'):
            shared = policy['freight_policies'][rule['freight_policy']]
            if (shared['treatment'] != 'optional_separately_stated_exempt'
                    or not resolution or resolution['profile'] not in shared['profiles']
                    or quote['shipping_method'] not in shared['methods'] or not shared['pickup_offer_reference']
                    or not shared['authority_reference'] or tax_class in rule['classes']):
                raise ValueError('Freight exemption does not cover this jurisdiction and method')
            rule_class = {'rate_ids': [], 'zero_reason': 'optional_separately_stated_freight'}
        else:
            if kind == 'shipping' and policy['version'] == 2 and not rule.get('freight_review_reference'):
                raise ValueError('Missing reviewed freight policy')
            rule_class = (rule['dynamic_classes'][item] if dynamic is not None and kind == 'merchandise'
                          else rule['classes'][tax_class])
        approved_rates = set(rule_class['rate_ids'])
        if scoped:
            outcome = ('zero_taxable_base' if not net else 'no_collection' if no_collection
                       else 'positive_tax' if _money(line['tax']) else 'rounded_zero' if approved_rates else 'exempt')
            if line['tax_outcome'] != outcome:
                raise ValueError('Line tax outcome differs from reviewed dependency')
        if set(allocations) - approved_rates or (net and set(allocations) != approved_rates):
            raise ValueError('Tax evidence rate identities differ from approved class')
        if sum(allocations.values(), Decimal(0)).quantize(CENT, rounding=ROUND_HALF_UP) != _money(line['tax']):
            raise ValueError('Tax line allocations do not reconcile')
        if not any(allocations.values()):
            reason = rule_class.get('zero_reason') if net else 'zero_net_amount'
            if not reason or reason != line.get('zero_reason'):
                raise ValueError('Missing reviewed zero tax reason')
        for rate, amount in allocations.items():
            if policy['version'] == 2 and net:
                percent = _decimal(rule['rates'][rate].get('rate_percent'))
                expected = net * percent / 100
                rounded = expected.quantize(CENT, rounding=ROUND_HALF_UP)
                if percent > 100 or amount.quantize(CENT, rounding=ROUND_HALF_UP) != rounded:
                    raise ValueError('Checkout allocation differs from approved percentage')
                calculated[kind][rate] += rounded if rounding == 'line' else expected
            totals[kind][rate] += amount
        if net or kind == 'merchandise':
            expected_items[item][0] += qty
            expected_items[item][1] += net
    if {key[1] for key in seen_lines if key[0] == 'merchandise'} != set(signed_lines):
        raise ValueError('Incomplete channel tax merchandise evidence')
    if _money(event['commercial']['shipping']) and not any(kind == 'shipping' for kind, _ in seen_lines):
        raise ValueError('Missing paid shipping evidence')
    actual_items = defaultdict(lambda: [Decimal(0), Decimal(0)])
    for row in values['items']:
        qty = _decimal(row['qty'])
        actual_items[row['item_code']][0] += qty
        actual_items[row['item_code']][1] += qty * _money(row['rate'])
    if expected_items != actual_items:
        raise ValueError('Channel tax evidence differs from the ERP draft')
    accounts = defaultdict(Decimal)
    seen_rates = set()
    for component in quote['components']:
        rate = component['rate_id']
        approved = rule['rates'][rate]
        if resolution and f"{approved['level']}:{approved['jurisdiction_id']}" not in resolution['profile'].split('|'):
            raise ValueError('Tax rate jurisdiction differs from the resolved profile')
        if rate in seen_rates or any(component[k] != approved[k] for k in
                ('level', 'authority', 'jurisdiction_id', 'account_head')):
            raise ValueError('Unapproved channel tax jurisdiction or liability')
        if rule.get('dynamic_jurisdictions_active') is True:
            from .co_gis_policy import ENRICHED_COMPONENT_FIELDS
            if any(component.get(k) != approved.get(k) for k in ENRICHED_COMPONENT_FIELDS):
                raise ValueError('Dynamic Colorado tax component metadata differs from approved determination')
        seen_rates.add(rate)
        merchandise, shipping = (_money(component[key]) for key in ('merchandise_tax', 'shipping_tax'))
        if (merchandise != totals['merchandise'][rate].quantize(CENT, rounding=ROUND_HALF_UP)
                or shipping != totals['shipping'][rate].quantize(CENT, rounding=ROUND_HALF_UP)
                or merchandise + shipping != _money(component['tax_amount'])):
            raise ValueError('Channel tax components do not reconcile')
        if policy['version'] == 2 and any(
                observed != calculated[kind][rate].quantize(CENT, rounding=ROUND_HALF_UP)
                for kind, observed in (('merchandise', merchandise), ('shipping', shipping))):
            raise ValueError('Checkout rate total differs from approved rounding')
        accounts[component['account_head']] += merchandise + shipping
    net = sum(amount[1] for amount in actual_items.values())
    tax = sum(accounts.values())
    if (seen_rates != set(totals['merchandise']) | set(totals['shipping'])
            or tax != _money(quote['tax_total']) or tax != _money(event['commercial']['tax'])
            or net + tax != _money(event['total']) or net + tax != _money(quote['calculated_total'])):
        raise ValueError('Channel tax totals differ from signed checkout')
    return [dict(account_head=account, tax_amount=str(amount)) for account, amount in accounts.items() if amount]


def summarize_jurisdiction_liabilities(quotes, *, start_date=None, end_date=None):
    """Aggregate verified transaction tax quotes by jurisdiction, remittance channel, and ERP liability account.

    Supports Colorado Revenue Online / SUTS filing reconciliation directly from immutable
    signed transaction evidence without creating a separate ERP ledger account per municipality.
    """
    by_jurisdiction = {}
    by_account = defaultdict(Decimal)
    by_channel = defaultdict(Decimal)
    orders_counted = 0

    for quote in quotes:
        if not isinstance(quote, dict):
            continue
        components = quote.get('components') or []
        quote_day = None
        if isinstance(quote.get('co_gis'), dict):
            quote_day = quote['co_gis'].get('day')
        if not quote_day and components and isinstance(components[0], dict):
            quote_day = components[0].get('effective_date')
        if start_date and (not quote_day or quote_day < start_date):
            continue
        if end_date and (not quote_day or quote_day > end_date):
            continue
        orders_counted += 1
        for comp in components:
            amount = _money(comp.get('tax_amount'))
            account = _text(comp.get('account_head'), 'account_head')
            channel = str(comp.get('remittance_channel') or 'unclassified').strip()
            route = str(comp.get('administration_route') or 'legacy_static').strip()
            location_code = str(comp.get('location_code') or '').strip()
            level = str(comp.get('level') or '').strip()
            jid = str(comp.get('jurisdiction_id') or '').strip()
            authority = str(comp.get('authority') or '').strip()
            tax_type = str(comp.get('tax_type') or 'Sales').strip()
            rate_pct = str(comp.get('rate_percent') or '').strip()
            key = (channel, route, account, location_code, level, jid, authority, tax_type, rate_pct)
            bucket = by_jurisdiction.setdefault(key, {
                'remittance_channel': channel,
                'administration_route': route,
                'account_head': account,
                'location_code': location_code,
                'level': level,
                'jurisdiction_id': jid,
                'authority': authority,
                'tax_type': tax_type,
                'rate_percent': rate_pct,
                'tax_amount': Decimal('0.00'),
                'order_count': 0,
            })
            bucket['tax_amount'] += amount
            bucket['order_count'] += 1
            by_account[account] += amount
            by_channel[channel] += amount

    rows = []
    for key in sorted(by_jurisdiction):
        row = dict(by_jurisdiction[key])
        row['tax_amount'] = str(row['tax_amount'].quantize(CENT))
        rows.append(row)
    return {
        'order_count': orders_counted,
        'rows': rows,
        'totals_by_account': {k: str(v.quantize(CENT)) for k, v in sorted(by_account.items())},
        'totals_by_remittance_channel': {k: str(v.quantize(CENT)) for k, v in sorted(by_channel.items())},
    }
