"""ERP-owned geographic reviews, separate from commercial tax classifications."""
import json

import frappe

from rootedops_commerce.geographic_eligibility import ACTIONS, MODES, policy_revision
from rootedops_commerce.item_tax_review import can_review, utc_day

DOCTYPE = 'Commerce Geographic Review'


def _find(item, day=None):
    filters = {'item': item}
    if day is not None:
        filters['effective_from'] = ('<=', day)
    rows = frappe.get_all(DOCTYPE, filters=filters, fields=['name', 'policy_json'],
                          order_by='effective_from desc', limit_page_length=1)
    return dict(revision=rows[0]['name'], policy=json.loads(rows[0]['policy_json'])) if rows else None


def summary(item, day):
    current = _find(item, day)
    if current is None:
        return dict(status='review_required', revision=None)
    policy = current['policy']
    status = ('review_expired' if policy['review_expires'] and policy['review_expires'] < day else
              'pending' if any(rule['mode'] == 'pending' for rule in policy['rules'].values()) else 'reviewed')
    return dict(status=status, revision=current['revision'])


@frappe.whitelist(methods=['GET'])
def geographic_status(item):
    frappe.get_doc('Item', item).check_permission('read')
    return dict(current=_find(item, utc_day()), latest=_find(item), can_review=can_review(),
                actions=ACTIONS, modes=MODES, day=utc_day())


@frappe.whitelist(methods=['POST'])
def approve_geographic_review(item, effective_from, reference, rules, review_expires=None, expected_prior=''):
    if not can_review():
        frappe.throw('Geographic review requires Accounts Manager', frappe.PermissionError)
    doc = frappe.get_doc('Item', item, for_update=True)
    doc.check_permission('read')
    if doc.disabled or effective_from < utc_day():
        frappe.throw('Review requires an active Item and a current or future effective date')
    policy = dict(version=1, item=item, effective_from=effective_from, review_expires=review_expires or None,
                  reviewer=frappe.session.user, reference=reference.strip(), prior_revision=expected_prior or None,
                  rules=frappe.parse_json(rules))
    identity = policy_revision(policy)
    previous = _find(item)
    if previous and previous['revision'] == identity:
        return previous
    if ((previous['revision'] if previous else '') != (expected_prior or '')
            or previous and effective_from <= previous['policy']['effective_from']):
        frappe.throw('Geographic review changed or the date conflicts with a retained version')
    record = frappe.get_doc(dict(doctype=DOCTYPE, item=item, effective_from=effective_from,
                                 policy_json=json.dumps(policy, sort_keys=True)))
    record.insert(ignore_permissions=True, set_name=identity)
    return _find(item)
