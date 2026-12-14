"""Review an ERP Item's commercial classification independently of its channels."""
from datetime import date, datetime, timezone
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
    return dict(item=item, day=today, current=current, latest=latest, can_review=can_review(),
                options={key: value[0] for key, value in OPTIONS.items()},
                legacy_commercial_class=(frappe.conf.get('commerce_tax_item_class_map') or {}).get(item))


@frappe.whitelist(methods=['POST'])
def approve_item_tax(item, category, effective_from, review_reference, expected_prior=''):
    if not can_review():
        frappe.throw('Commerce Item tax review requires Accounts Manager', frappe.PermissionError)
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
                                 gis_classification=gis_class, reviewer=frappe.session.user,
                                 effective_from=day, review_reference=reference,
                                 prior_review=prior['name'] if prior else None))
    review.insert(ignore_permissions=True, set_name=identity)
    return _review(item)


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
