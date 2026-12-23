"""Plan an additive update of the ERP authoritative item classification map."""

import hashlib
import json

from tax_policy import CLASSES

FREIGHT_CLASS = "shipping"


def plan_coverage(policy, installed, *, required=(), extensions=None, shipping_item=None):
    if not isinstance(installed, dict) or any(value not in CLASSES | {FREIGHT_CLASS} for value in installed.values()):
        raise ValueError('Invalid installed item classification map')
    approved = dict(policy['approved'])
    for code, review in (extensions or {}).items():
        if (not code or code in policy['blocked'] or not isinstance(review, dict)
                or review.get('tax_class') not in (
                    {FREIGHT_CLASS} if code == shipping_item else CLASSES)
                or not str(review.get('review_reference') or '').strip()
                or not str(review.get('reviewed_by') or '').strip()
                or code in approved):
            raise ValueError('Invalid separately reviewed Item classification')
        approved[code] = review['tax_class']
    if shipping_item:
        required = {*required, shipping_item}
        if approved.get(shipping_item) not in (None, FREIGHT_CLASS):
            raise ValueError('Configured freight Item must have a separate shipping classification')
    additions = {k: v for k, v in approved.items() if k not in installed}
    conflicts = sorted(k for k in approved.keys() & installed.keys() if approved[k] != installed[k])
    result = dict(additions=additions, conflicts=conflicts,
                  unexpected=sorted(installed.keys() - approved.keys()),
                  blocked=sorted(set(installed) & policy['blocked']),
                  unclassified=sorted(set(required) - approved.keys()),
                  approved_count=len(approved), installed_count=len(installed))
    digest = hashlib.sha256(json.dumps(
        [result, installed, approved, extensions, sorted(set(required)), shipping_item],
        sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return dict(result, review_sha256=digest)


def reconcile_coverage(policy, installed, *, expected_digest, required=(), extensions=None, shipping_item=None):
    plan = plan_coverage(policy, installed, required=required, extensions=extensions, shipping_item=shipping_item)
    if plan['review_sha256'] != expected_digest:
        raise ValueError('Classification plan changed since review')
    if any(plan[key] for key in ('conflicts', 'unexpected', 'blocked', 'unclassified')):
        raise ValueError('Resolve invalid classifications before applying the reviewed plan')
    return {**installed, **plan['additions']}
