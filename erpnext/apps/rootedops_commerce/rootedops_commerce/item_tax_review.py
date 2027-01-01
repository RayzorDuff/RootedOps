"""Review an ERP Item's commercial classification independently of its channels."""
from datetime import date, datetime, timedelta, timezone
import hashlib
import re

import frappe

DOCTYPE = 'Commerce Item Tax Review'
REVIEW_ROLES = {'Accounts Manager', 'System Manager'}
OPTIONS = {
    'culinary_food': ('Culinary food', 'grocery_food', 623),
    'cultivation_supply': ('Cultivation supplies', 'cultivation_supply', 1),
    'ordinary_merchandise': ('Ordinary merchandise', 'other_reviewed', 1),
    'dietary_supplement': ('Labeled dietary supplement', 'other_reviewed', 235),
}
# Dedicated integration roles (config/erpnext-integration-identities). They may read
# classifications. Only the requests role may record one, and only for a named
# ERPNext user who holds a review role; it can never review in its own name.
REQUESTS_ROLE = 'RootedOps Catalog Requests'
METADATA_ROLE = 'RootedOps Catalog Metadata'
FIELDS = ('name', 'item', 'effective_from', 'category', 'commercial_class', 'gis_classification',
          'review_reference', 'reviewer', 'prior_review')


def utc_day():
    return datetime.now(timezone.utc).date().isoformat()


def _review(item, day=None):
    filters = {'item': item}
    if day is not None:
        filters['effective_from'] = ('<=', day)
    rows = frappe.get_all(DOCTYPE, filters=filters, fields=FIELDS, limit_page_length=1,
                          order_by='effective_from desc')
    return dict(rows[0], effective_from=str(rows[0]['effective_from'])) if rows else None


def can_review():
    return bool(REVIEW_ROLES.intersection(frappe.get_roles()))


@frappe.whitelist(methods=['GET'])
def item_tax_status(item):
    frappe.get_doc('Item', item).check_permission('read')
    today = utc_day()
    current = _review(item, today)
    latest = _review(item)
    history = frappe.get_all(DOCTYPE, filters={'item': item}, fields=FIELDS, limit_page_length=20,
                             order_by='effective_from desc')
    return dict(item=item, day=today, current=current, latest=latest, can_review=can_review(),
                history=[dict(row, effective_from=str(row['effective_from'])) for row in history],
                options={key: value[0] for key, value in OPTIONS.items()},
                legacy_commercial_class=(frappe.conf.get('commerce_tax_item_class_map') or {}).get(item))


@frappe.whitelist(methods=['POST'])
def approve_item_tax(item, category, effective_from, review_reference, expected_prior=''):
    if not can_review():
        frappe.throw('Commerce Item tax review requires Accounts Manager', frappe.PermissionError)
    return _record_review(item, category, effective_from, review_reference, expected_prior, frappe.session.user)


def _record_review(item, category, effective_from, review_reference, expected_prior, reviewer):
    doc = frappe.get_doc('Item', item, for_update=True)
    doc.check_permission('read')
    day = date.fromisoformat(effective_from).isoformat()
    reference = review_reference.strip()
    if (doc.disabled or day != effective_from or day < utc_day() or category not in OPTIONS
            or not reference or len(reference) > 240 or not reference.isprintable()):
        frappe.throw('Review requires an enabled Item, reviewed category, reference and current or future date')
    _, tax_class, gis_class = OPTIONS[category]
    identity = hashlib.sha256(f'{item}\0{day}'.encode()).hexdigest()
    prior = _review(item)
    if prior and prior['name'] == identity and (prior['category'], prior['review_reference'], prior['prior_review'] or '') == (
            category, reference, expected_prior or ''):
        return prior
    if ((prior['name'] if prior else '') != (expected_prior or '') or prior and day <= prior['effective_from']):
        frappe.throw('Tax review changed or date conflicts with retained evidence; refresh the Item')
    review = frappe.get_doc(dict(doctype=DOCTYPE, item=item, category=category, commercial_class=tax_class,
                                 gis_classification=gis_class, reviewer=reviewer,
                                 effective_from=day, review_reference=reference,
                                 prior_review=prior['name'] if prior else None))
    review.insert(ignore_permissions=True, set_name=identity)
    return _review(item)


def _require_role(*roles):
    if not (REVIEW_ROLES | set(roles)).intersection(frappe.get_roles()):
        frappe.throw('Commerce classification access requires the catalog integration role', frappe.PermissionError)


@frappe.whitelist(methods=['GET'])
def tax_classification_options():
    """The classifications this site reviews, for the MushroomProcess dropdown."""
    _require_role(REQUESTS_ROLE, METADATA_ROLE)
    return [dict(value=key, label=value[0]) for key, value in OPTIONS.items()]


def _public(review):
    return review and dict(review_id=review['name'], category=review['category'],
                           label=OPTIONS.get(review['category'], (review['category'],))[0],
                           effective_from=review['effective_from'], reviewer=review['reviewer'],
                           review_reference=review['review_reference'], gis_classification=review['gis_classification'])


@frappe.whitelist(methods=['GET'])
def catalog_item_classification(item):
    """Effective classification of one Item, and a later one that is already recorded."""
    _require_role(REQUESTS_ROLE)
    doc = frappe.get_doc('Item', item)
    doc.check_permission('read')
    current, latest = _review(item, utc_day()), _review(item)
    return dict(item=item, disabled=bool(doc.disabled), day=utc_day(), current=_public(current),
                scheduled=_public(latest) if latest and latest != current else None)


@frappe.whitelist(methods=['GET'])
def checkout_products(site_key, products, items='[]', provider='woocommerce'):
    """Items and effective classifications behind sellable WooCommerce IDs (a variation or a simple product).

    Read-only input for the pre-payment tax check. A product without an ERPNext mapping is null, and an
    Item without a review has none; nothing is assumed. ``items`` adds Items the caller already knows.
    """
    _require_role(METADATA_ROLE)
    products, codes = ({str(value) for value in frappe.parse_json(raw)} for raw in (products, items))
    if len(products) > 100 or len(codes) > 100 or any(not re.fullmatch('[1-9][0-9]{0,18}', value) for value in products):
        frappe.throw('Bounded list of WooCommerce product IDs required')
    scope = dict(provider=provider, site_key=site_key)
    found = {}
    for column in ('external_product_id', 'external_variation_id') if products else ():
        for row in frappe.get_all('Commerce Channel Mapping', filters=dict(scope, **{column: ('in', sorted(products))}),
                                  fields=['name', 'item', 'external_product_id', 'external_variation_id', 'external_sku',
                                          'mushroomprocess_ecommerce_id'], limit_page_length=0):
            variation = row.external_variation_id if row.external_variation_id not in (None, '', '0') else ''
            if (variation or row.external_product_id) in products:
                found.setdefault(variation or row.external_product_id, {})[row.name] = row
    mapped = {}
    for product in products:
        rows = list(found.get(product, {}).values())
        if len(rows) == 1:
            row, ecommerce_id = rows[0], str(rows[0].mushroomprocess_ecommerce_id or '')
            codes.add(row.item)
            mapped[product] = dict(item=row.item, sku=row.external_sku or '', product_id=int(row.external_product_id),
                                   ecommerce_id=int(ecommerce_id) if ecommerce_id.isdigit() and int(ecommerce_id) else None)
        else:
            mapped[product] = dict(item=None, ambiguous=True) if rows else None
    day = utc_day()
    disabled = {row.name: bool(row.disabled) for row in frappe.get_all(
        'Item', filters={'name': ('in', sorted(codes))}, fields=['name', 'disabled'], limit_page_length=0)} if codes else {}
    state = {}
    for code in codes & set(disabled):
        review = _review(code, day)
        state[code] = dict(disabled=disabled[code], review=review and dict(
            review_id=review['name'], commercial_class=review['commercial_class'],
            gis_classification=int(review['gis_classification']), effective_from=review['effective_from']))
    return dict(day=day, products=mapped, items=state)


def verify_checkout_review(item, evidence, on_date):
    """Compare classification evidence signed at checkout with the retained review it names."""
    review = frappe.db.get_value(DOCTYPE, evidence['review_id'],
                                 ['item', 'effective_from', 'commercial_class', 'gis_classification'], as_dict=True)
    if (not review or review.item != item or str(review.effective_from) > on_date
            or review.commercial_class != evidence['commercial_class']
            or int(review.gis_classification) != evidence['gis_classification']):
        raise ValueError('Checkout classification differs from its ERP Item tax review')
    return review.commercial_class


@frappe.whitelist(methods=['POST'])
def record_catalog_classification(item, category, operator, request_id, mapping='', expected_prior=''):
    """Record the classification an operator chose in MushroomProcess.

    The review is the same immutable record as in the Item form and passes the same checks. The
    reviewer is the operator, who must be an enabled ERPNext user with a review role; the record's
    owner stays the integration user that submitted it. The effective date and the reference are
    derived. A refusal is returned, not raised, so that the operator sees the reason.
    """
    if REQUESTS_ROLE not in frappe.get_roles():
        frappe.throw('Recording an operator classification requires the catalog requests role', frappe.PermissionError)

    def refused(code, message):
        return dict(status='refused', code=code, message=message)

    if not re.fullmatch('[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}', str(request_id)) or not re.fullmatch('[0-9]{0,18}', str(mapping)):
        frappe.throw('Request identity required')
    operator = str(operator or '').strip().lower()
    user = frappe.db.get_value('User', operator, ['name', 'enabled'], as_dict=True) if operator else None
    if not user or not user.enabled or not REVIEW_ROLES.intersection(frappe.get_roles(user.name)):
        return refused('not_authorized', f'{operator or "The operator"} is not an enabled ERPNext user with the Accounts Manager '
                                         'role, which tax classification requires.')
    if category not in OPTIONS:
        return refused('invalid_classification', 'ERPNext does not offer this classification. Refresh the list and choose again.')
    doc = frappe.get_doc('Item', item, for_update=True)
    doc.check_permission('read')
    if doc.disabled:
        return refused('item_disabled', f'ERPNext Item {item} is disabled.')
    today = utc_day()
    current, latest = _review(item, today), _review(item)
    if latest and latest['category'] == category:
        return dict(status='unchanged', review=_public(latest))
    if latest and latest['effective_from'] > today:
        return refused('change_scheduled', f'A change to {OPTIONS[latest["category"]][0]} is already recorded for '
                                           f'{latest["effective_from"]}. Review it in ERPNext.')
    if (latest['name'] if latest else '') != (expected_prior or ''):
        return refused('changed_in_erpnext', 'The classification changed in ERPNext after this page loaded it. '
                                             'Review the current one and choose again.')
    # One review per Item and day is retained. A second one the same day starts the next day.
    day = today
    if latest and latest['effective_from'] == today:
        day = (date.fromisoformat(today) + timedelta(days=1)).isoformat()
    reference = (f'{OPTIONS[category][0]}: chosen in MushroomProcess Inventory & Commerce Mapping'
                 f'{" for mapping " + str(mapping) if mapping else ""} (request {request_id})')
    return dict(status='recorded', review=_public(
        _record_review(item, category, day, reference, latest['name'] if latest else '', user.name)))


@frappe.whitelist(methods=['GET'])
def channel_item_tax_status(provider, site_key, product_id, variation_id=''):
    from rootedops_commerce.contract import mapping_key

    key = mapping_key(provider, site_key, product_id, variation_id or None)
    mapping = frappe.get_doc('Commerce Channel Mapping', key)
    mapping.check_permission('read')
    item = frappe.get_doc('Item', mapping.item)
    item.check_permission('read')
    day = utc_day()
    review = _review(item.name, day) if not item.disabled else None
    from rootedops_commerce.geographic_review import summary

    return dict(item=item.name, provider=mapping.provider, site_key=mapping.site_key,
                product_id=mapping.external_product_id, variation_id=mapping.external_variation_id or '',
                ecommerce_id=mapping.mushroomprocess_ecommerce_id, sku=mapping.external_sku,
                review=review, geographic=summary(item.name, day), legacy_commercial_class=(frappe.conf.get('commerce_tax_item_class_map') or {}).get(item.name))


def validate_policy_review(policy, item, on_date):
    config = policy['co_gis']
    identity = config['item_reviews'][item]
    if not re.fullmatch('[a-f0-9]{64}', identity):
        raise ValueError('Invalid ERP Item tax review identity')
    review = frappe.get_doc(DOCTYPE, identity)
    if (review.item != item or str(review.effective_from) > on_date
            or review.commercial_class != policy['item_classes'][item]
            or review.gis_classification != config['item_classifications'][item]):
        raise ValueError('Compiled policy differs from its retained ERP Item tax review')
    return review.commercial_class


def catalog_observed():
    """Local bench execution only. Read the policy selected by Frappe."""
    import json

    policy = frappe.conf['commerce_channel_tax_policy']
    digest = hashlib.sha256(json.dumps(policy, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return dict(catalog_job=frappe.conf['catalog_job'], catalog_active=frappe.conf['catalog_active'],
                policy_sha256=digest)
