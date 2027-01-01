"""Make current Colorado GIS determinations available to native Woo and checkout proof."""
from pathlib import Path
import sys

from co_admin_metadata import DEFAULT_MAX_AGE_DAYS, resolve_admin_evidence
from destination_jurisdiction import address_identity
from orders import OrderReview

# The same pure contract ships in the root-owned source and persistent ERP app.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'erpnext/apps/rootedops_commerce'))
from rootedops_commerce.co_gis_policy import (
    DATASET,
    ENRICHED_COMPONENT_FIELDS,
    PROVIDER,
    calculate_authoritative_tax,
    classification,
    dynamic_enabled,
    effective_rule,
    extract_rate_bindings,
    with_item_reviews,
)


def scope(policy, destination, method, pickup_origin=None):
    pickup = policy.get('pickup', {}).get(method)
    if pickup is not None:
        destination = pickup['origin']
    if method.startswith('pickup_location:'):
        try:
            if pickup is None or address_identity(pickup_origin)[1] != address_identity(destination)[1]:
                raise ValueError('Native pickup origin differs from the reviewed policy')
        except (AttributeError, TypeError, ValueError) as error:
            raise OrderReview('tax_sourcing_method_review') from error
    address, reference = address_identity(destination)
    return address, reference, pickup


def item_determinations(policy, address, reference, day, item_codes, provider, *, geography_required=False):
    """Resolve ERP Items and geography independently of a checkout or native channel IDs."""
    ids = {classification(policy, item) for item in item_codes} or ({'1'} if geography_required else set())
    if ids and provider is None:
        raise ValueError('Colorado GIS calculator unavailable')
    determinations = {}
    for code in sorted(ids):
        result = provider(address, day, int(code))
        if (result['matched_address_ref'], result['effective_date']) != (reference, day):
            raise ValueError('Colorado GIS returned an unrelated determination')
        determinations[code] = dict(
            classification_id=result['classification_id'], location_code=result['location_code'],
            record_id=result['record_id'], total_rate=format(result['total_rate'].normalize(), 'f'),
            taxes=[dict(row, rate=format(row['rate'].normalize(), 'f')) for row in result['taxes']])
    return dict(version=1, provider=PROVIDER, dataset=DATASET, address_ref=reference,
                day=day, determinations=determinations)


def _gis_diagnostic_reason(error):
    reason = getattr(error, 'reason', None)
    if isinstance(reason, str) and reason:
        return reason
    if isinstance(error, KeyError):
        return 'gis_policy_mapping_missing'
    msg = str(error)
    if 'calculator unavailable' in msg:
        return 'gis_provider_unavailable'
    if 'unrelated determination' in msg:
        return 'gis_determination_mismatch'
    if 'jurisdiction set' in msg:
        return 'gis_unapproved_jurisdiction_set'
    if 'freight' in msg.lower():
        return 'gis_freight_unreviewed'
    if 'rate ID' in msg:
        return 'gis_rate_id_unreviewed'
    if 'liability' in msg:
        return 'gis_liability_unreviewed'
    if 'evidence_id' in msg:
        return 'gis_invalid_evidence_id'
    return 'gis_policy_rule_rejected'


def _gis_diagnostic_code(error):
    code = getattr(error, 'error_code', None)
    if isinstance(code, str) and code:
        return code
    return 'colorado_gis_review'


def _gis_diagnostic_details(error):
    details = getattr(error, 'details', None)
    return dict(details) if isinstance(details, dict) else None


def resolve_admin_for_policy(policy, evidence, day, admin_metadata=None):
    """Resolve compact per-transaction administration evidence when decoupled metadata mode is enabled."""
    if not dynamic_enabled(policy):
        return None
    dyn = policy['co_gis']['dynamic_jurisdictions']
    meta_cfg = dyn.get('administration_metadata')
    if meta_cfg is None:
        return None
    max_age = meta_cfg.get('max_cache_age_days', DEFAULT_MAX_AGE_DAYS)
    mode = meta_cfg.get('mode', 'upstream_or_cache')
    try:
        if mode == 'upstream_only' or admin_metadata is None:
            return resolve_admin_evidence(evidence, day, cache=None, max_age_days=max_age)
        if callable(admin_metadata):
            return admin_metadata(evidence, day, max_age_days=max_age)
        if hasattr(admin_metadata, 'resolve'):
            return admin_metadata.resolve(evidence, day, max_age_days=max_age)
        if isinstance(admin_metadata, dict):
            return resolve_admin_evidence(evidence, day, cache=admin_metadata, max_age_days=max_age)
        raise LookupError('administration_metadata_unavailable')
    except LookupError as err:
        reason = str(err) if str(err) else 'administration_metadata_unavailable'
        raise OrderReview('tax_collection_scope_review', reason=reason) from err


def determine(policy, address, reference, day, method, item_codes, paid_freight, provider, *, admin_metadata=None):
    try:
        needs_geography = paid_freight or policy['co_gis'].get('approved_jurisdiction_sets') is not None
        evidence = item_determinations(policy, address, reference, day, item_codes, provider,
                                       geography_required=needs_geography)
        admin_evidence = resolve_admin_for_policy(policy, evidence, day, admin_metadata=admin_metadata)
        rule = effective_rule(
            policy, evidence, reference, day, method, item_codes, paid_freight,
            admin_evidence=admin_evidence,
        )
        if admin_evidence is not None:
            rule = dict(rule, admin_evidence=admin_evidence)
        return evidence, rule
    except OrderReview:
        raise
    except (ArithmeticError, KeyError, TypeError, ValueError) as error:
        raise OrderReview(
            _gis_diagnostic_code(error),
            reason=_gis_diagnostic_reason(error),
            details=_gis_diagnostic_details(error),
        ) from error


def calculate_quote_preview(policy, address, reference, day, method, item_codes, paid_freight, provider, *,
                            admin_metadata=None):
    """Evaluate Stage 1 authoritative tax calculation separately from Stage 2 business/remittance readiness.

    Returns both the calculated authoritative tax determination and whether business collection
    and remittance readiness authorize order acceptance.
    """
    needs_geography = paid_freight or policy['co_gis'].get('approved_jurisdiction_sets') is not None
    try:
        evidence = item_determinations(policy, address, reference, day, item_codes, provider,
                                       geography_required=needs_geography)
    except (ArithmeticError, KeyError, TypeError, ValueError) as error:
        raise OrderReview('colorado_gis_review', reason=_gis_diagnostic_reason(error)) from error
    admin_evidence = None
    admin_error = None
    try:
        admin_evidence = resolve_admin_for_policy(policy, evidence, day, admin_metadata=admin_metadata)
    except OrderReview as error:
        admin_error = error
    calculation = calculate_authoritative_tax(
        policy, evidence, reference, day, item_codes, admin_evidence=admin_evidence,
    )
    if admin_error is not None:
        return {
            'tax_calculated': True,
            'determination': calculation,
            'readiness': {
                'ready': False,
                'error': admin_error.code,
                'reason': admin_error.reason,
            },
        }
    try:
        effective_rule(
            policy, evidence, reference, day, method, item_codes, paid_freight,
            admin_evidence=admin_evidence,
        )
        readiness = {'ready': True, 'error': None, 'reason': None}
    except (ArithmeticError, KeyError, TypeError, ValueError) as error:
        readiness = {
            'ready': False,
            'error': _gis_diagnostic_code(error),
            'reason': _gis_diagnostic_reason(error),
        }
        details = _gis_diagnostic_details(error)
        if details:
            readiness.update(details)
    return {
        'tax_calculated': True,
        'determination': calculation,
        'readiness': readiness,
    }


def cart_rates(data, config, day, provider, catalog=None, *, admin_metadata=None):
    from channel_tax import ordinary_domestic
    from checkout_catalog import resolve

    policy = config['channel_tax_policy']
    method = data['method']
    if not policy['valid_from'] <= day <= (day if policy['valid_through'] is None else policy['valid_through']):
        raise ValueError('Checkout policy is out of date')
    address, reference, pickup = scope(policy, data['address'], method, data.get('pickup_origin'))
    products = data['products']
    if not isinstance(products, list) or not 1 <= len(products) <= 100 or any(
            type(product) is not int or not 0 < product < 2**63 for product in products):
        raise ValueError('Bounded set of native Woo products required')
    known, item_tax = resolve(config, products, catalog, day)
    if any(str(product) not in known for product in products):
        raise OrderReview('item_unmapped')
    mappings = {str(product): known[str(product)]['erp_item_code'] for product in products}
    policy = with_item_reviews(policy, item_tax)
    if not ordinary_domestic(address):
        raise ValueError('Unsupported commerce destination')
    if address['state'] != 'CO':
        rule = policy['no_collection'][address['state']]
        if (pickup or address['state'] == 'AK' or rule['determination'] != 'reviewed_no_obligation'
                or rule['covers_local_obligations'] is not True or not rule['review_reference']):
            raise ValueError('Missing domestic no-collection policy')
        by_product = {product: {} for product in mappings}
    elif pickup is not None and pickup.get('co_gis') is not True:
        rule = pickup
        if any(policy['item_classes'][item] not in rule['classes'] for item in mappings.values()):
            raise OrderReview('tax_classification_review', reason='class_missing_in_tax_policy')
        by_product = {product: {rate: rule['rates'][rate] for rate in
                               rule['classes'][policy['item_classes'][item]]['rate_ids']}
                      for product, item in mappings.items()}
    else:
        _, rule = determine(policy, address, reference, day, method, mappings.values(), False, provider,
                            admin_metadata=admin_metadata)
        by_product = {product: {rate: rule['rates'][rate] for rate in rule['dynamic_classes'][item]['rate_ids']}
                      for product, item in mappings.items()}
    if (not rule['valid_from'] <= day <= (day if rule['valid_through'] is None else rule['valid_through']) or method and method not in rule['shipping_methods']
            or rule['retail_delivery_fee']['disposition'] != 'not_due'):
        raise ValueError('Cart is outside the approved tax scope')
    return {
        product: {
            key: {
                **{field: row[field] for field in ('rate_percent', 'native_label') if field in row},
                **({'dynamic': True} if row.get('dynamic') is True else {}),
            }
            for key, row in rates.items()
        }
        for product, rates in by_product.items()
    }
