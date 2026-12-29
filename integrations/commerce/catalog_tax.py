"""Compile reviewed ERP Item tax evidence into the existing checkout policy."""
from copy import deepcopy
from datetime import date
import re

from checkout_co_gis import classification
from destination_jurisdiction import policy_digest

WOO_TAX = {'tax_status': 'taxable', 'tax_class': ''}
DIGEST = re.compile('[a-f0-9]{64}')
ITEM_SERIAL = ('item', 'commercial_class', 'gis_classification', 'effective_from', 'name')


def same_link(row, erp):
    return bool(row.get('source_key')) and all(
        str(row.get(key) or '') == str(erp.get(other) or '')
        for key, other in (('erp_item_code', 'item'), ('provider', 'provider'), ('site_key', 'site_key'),
                           ('ecommerce_id', 'ecommerce_id'), ('product_id', 'product_id'),
                           ('variation_id', 'variation_id'), ('sku', 'sku'))
    ) and bool(row.get('erp_item_code') and row.get('sku') and row.get('product_id'))


def target(row):
    parent, variation = str(row.get('product_id') or ''), str(row.get('variation_id') or '')
    if not re.fullmatch('[1-9][0-9]*', parent) or variation and not re.fullmatch('[1-9][0-9]*', variation):
        raise ValueError('Reviewed Woo product or variation identity required')
    return variation or parent


def inspect_cohort(rows, erp_links, woo_rows, candidates, day):
    """Produce exact identity-based migration findings and narrowly scoped Woo changes."""
    if len(rows) > 1000 or date.fromisoformat(day).isoformat() != day:
        raise ValueError('Bounded dated catalog snapshot required')
    findings, seen = {}, set()
    for row in rows:
        key = str(row['ecommerce_id'])
        if key in findings:
            raise ValueError('Duplicate catalog mapping')
        erp = erp_links.get(key) or {}
        review = erp.get('review')
        result = findings[key] = dict(ecommerce_id=row['ecommerce_id'], revision=row['revision'],
                                      erp_item_code=row.get('erp_item_code'), lifecycle_state=row['lifecycle_state'],
                                      review=None, issue=None, woo_change=None)
        if not same_link(row, erp):
            result['issue'] = 'erp_identity_mismatch'
            continue
        result['geographic'] = erp.get('geographic') or {}
        native_id = target(row)
        if native_id in seen:
            raise ValueError('Multiple mappings name the same native Woo product')
        seen.add(native_id)
        woo = woo_rows.get(native_id) or {}
        candidate = candidates.get(native_id)
        result['suggested_classification'] = candidate
        if review and review['item'] == row['erp_item_code'] and review['effective_from'] <= day and DIGEST.fullmatch(review['name']):
            result['review'] = {field: review[field] for field in ITEM_SERIAL}
            if candidate is not None and candidate != review['gis_classification']:
                result['candidate_disagreement'] = True
        if (str(woo.get('id')) != native_id or woo.get('sku') != row['sku']
                or (str(woo.get('parent_id')) != str(row['product_id']) if row.get('variation_id')
                    else woo.get('type') != 'simple')):
            result['issue'] = 'woo_identity_mismatch'
        elif result['review'] is None:
            result['issue'] = 'erp_review_required'
        else:
            result['woo'] = {key: woo.get(key) for key in WOO_TAX}
            if result['woo'] != WOO_TAX:
                result['issue'] = 'woo_tax_status_review'
                result['woo_change'] = dict(id=native_id, parent_id=str(row['product_id']) if row.get('variation_id') else '',
                                            sku=row['sku'], before=result['woo'], after=WOO_TAX.copy())
    return findings, sorted(set(woo_rows) - seen)


def compile_policy(base, rows, findings, include_drafts=()):
    """Build a deterministic candidate from approved reviews. Business policy stays unchanged."""
    policy = deepcopy(base)
    co = policy['co_gis']
    co['item_classifications'] = {}
    co['item_reviews'] = {}
    mappings, blocked = {}, []
    eligible = {'active', 'draft', 'review_required'}
    selected = set(map(str, include_drafts))
    if not selected <= set(findings):
        raise ValueError('Requested draft is missing from the reviewed mapping population')
    for row in sorted(rows, key=lambda value: value['ecommerce_id']):
        key = str(row['ecommerce_id'])
        if row['lifecycle_state'] != 'active' and key not in selected:
            continue
        result = findings[key]
        review = result['review']
        if (row['lifecycle_state'] not in eligible or result['issue']
                or row['site_key'] != base['site_key'] or row['provider'] != 'woocommerce'):
            blocked.append(key)
            continue
        item = row['erp_item_code']
        identity = review['name']
        if item in co['item_reviews'] and co['item_reviews'][item] != identity:
            raise ValueError('Inconsistent ERP tax review for the same Item')
        policy['item_classes'][item] = review['commercial_class']
        co['item_classifications'][item] = review['gis_classification']
        co['item_reviews'][item] = identity
        classification(policy, item)
        native_id = target(row)
        mappings[native_id] = dict(erp_item_code=item, sku=row['sku'], ecommerce_id=row['ecommerce_id'])
    return dict(policy=policy, policy_sha256=policy_digest(policy), mappings=mappings,
                blocked=blocked, ready=bool(mappings) and not blocked)


def readiness_projection(result, active_digests, plan, row):
    review = result['review'] or {}
    woo = result.get('woo') or {}
    digest = plan['policy_sha256']
    ready = (plan['ready'] and not result['issue'] and bool(review.get('name')) and set(active_digests) == {'checkout', 'woo', 'worker', 'erp'}
             and all(value == digest for value in active_digests.values())
             and plan['policy']['co_gis']['item_reviews'].get(row['erp_item_code']) == review.get('name')
             and target(row) in plan['mappings'])
    geographic = result.get('geographic') or {}
    return dict(geo_status=geographic.get('status'), geo_revision=geographic.get('revision'),
                review_id=review.get('name'), commercial_class=review.get('commercial_class'),
                effective_from=review.get('effective_from'), gis_classification=review.get('gis_classification'),
                woo_tax_status=woo.get('tax_status'), woo_tax_class=woo.get('tax_class'),
                policy_digest=digest if ready else None, issue=result['issue'] or (None if ready else 'policy_pending'))


def apply_woo_change(change, read, write):
    """Read exact identity and comparison state, then write only approved tax fields."""
    def state():
        row = read(change['parent_id'], change['id'])
        if (str(row.get('id')) != change['id'] or row.get('sku') != change['sku']
                or (str(row.get('parent_id')) != change['parent_id'] if change['parent_id']
                    else row.get('type') != 'simple')):
            raise ValueError('Woo identity changed after tax review')
        return {key: row.get(key) for key in WOO_TAX}

    if change['after'] != WOO_TAX:
        raise ValueError('Unsupported Woo tax projection')
    observed = state()
    if observed == WOO_TAX:
        return 'already_verified'
    if observed != change['before']:
        raise ValueError('Woo tax status changed after review')
    if change['parent_id']:
        # WooCommerce gives a variation its parent's tax status and ignores a status written to the variation,
        # so the status belongs to the parent and only the class to the variation.
        if observed['tax_status'] != WOO_TAX['tax_status']:
            read('', change['parent_id'])  # the caller's read guard (identity, draft-only) covers the parent too
            write('', change['parent_id'], {'tax_status': WOO_TAX['tax_status']})
        if observed['tax_class'] != WOO_TAX['tax_class']:
            write(change['parent_id'], change['id'], {'tax_class': WOO_TAX['tax_class']})
    else:
        write('', change['id'], WOO_TAX.copy())
    if state() != WOO_TAX:
        raise ValueError('Woo tax status could not be verified')
    return 'verified'


def preview_rate_updates(authorities, responses):
    """Suggest append-only native rows for already approved Sales or Grocery authorities."""
    from rootedops_commerce.co_gis_policy import fraction

    missing, uncovered = {}, set()
    for evidence in responses:
        if (evidence.get('provider'), evidence.get('dataset')) != ('co-ttr', 'co-ttr-current-v1'):
            raise ValueError('Reviewed Colorado GIS evidence required')
        for determination in evidence['determinations'].values():
            if not re.fullmatch(r'sha256:[a-f0-9]{64}', determination['record_id']):
                raise ValueError('An authoritative provider response fingerprint is required')
            for row in determination['taxes']:
                if row['answer'] != 'taxable' or not fraction(row['rate']):
                    continue
                key = row['level'] + ':' + row['id']
                authority = authorities.get(key) or {}
                config = authority.get('tax_types', {}).get(row['tax_type']) or {}
                if (row['name'] != authority.get('name') or not config.get('account_head')):
                    uncovered.add((key, row['tax_type']))
                    continue
                if row['rate'] not in config.get('rate_ids', {}):
                    missing[(key, row['tax_type'], row['rate'])] = dict(
                        jurisdiction=key, authority=row['name'], tax_type=row['tax_type'], fraction=row['rate'])
    manifest = [missing[key] for key in sorted(missing)]
    return dict(batches=[manifest[i:i + 256] for i in range(0, len(manifest), 256)],
                unresolved=[dict(jurisdiction=key, tax_type=tax_type) for key, tax_type in sorted(uncovered)])
