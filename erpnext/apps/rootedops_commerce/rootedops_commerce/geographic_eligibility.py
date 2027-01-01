"""Provider-neutral commercial eligibility contract. Authoritative policies belong to ERP."""
from datetime import date
import hashlib
import json
import re

ACTIONS = ('sale', 'shipping', 'delivery', 'pickup')
MODES = ('unrestricted', 'include', 'exclude', 'pending')
JURISDICTION = re.compile(r'[A-Z]{2}(?:-[A-Z0-9]{1,3})?')


def _date(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError('Canonical effective date required')
    return value


def policy_revision(document):
    required = {'version', 'item', 'effective_from', 'review_expires', 'reviewer',
                'reference', 'prior_revision', 'rules'}
    if not isinstance(document, dict) or set(document) != required or document['version'] != 1:
        raise ValueError('Invalid geographic policy version')
    for key in ('item', 'reviewer', 'reference'):
        value = document[key]
        if not isinstance(value, str) or not value.strip() or len(value) > 240 or not value.isprintable():
            raise ValueError('Item, reviewer and compliance reference required')
    start = _date(document['effective_from'])
    expiry = document['review_expires']
    if expiry is not None and _date(expiry) < start:
        raise ValueError('Review expiration precedes effective date')
    prior = document['prior_revision']
    if prior is not None and (not isinstance(prior, str) or not re.fullmatch('[a-f0-9]{64}', prior)):
        raise ValueError('Invalid prior geographic policy revision')
    if set(document['rules']) != set(ACTIONS):
        raise ValueError('Explicit scope required for sales, shipping, local delivery and pickup')
    for rule in document['rules'].values():
        if not isinstance(rule, dict) or set(rule) != {'mode', 'jurisdictions'} or rule['mode'] not in MODES:
            raise ValueError('Unknown geographic eligibility rule')
        scopes = rule['jurisdictions']
        if (not isinstance(scopes, list) or len(scopes) > 256
                or any(not isinstance(scope, str) or not JURISDICTION.fullmatch(scope) for scope in scopes)
                or scopes != sorted(set(scopes))
                or bool(scopes) != (rule['mode'] in ('include', 'exclude'))):
            raise ValueError('Explicit canonical country/region scopes required')
    return hashlib.sha256(json.dumps(document, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def evaluate(item, document, action, country, subdivision, day, *, accepted_revision=None):
    """Evaluate the current rule; dispatch callers supply the paid revision."""
    if action not in ACTIONS:
        raise ValueError('Unknown eligibility action')
    _date(day)
    if document is None:
        return dict(status='review_required', reason='missing_policy')
    revision = policy_revision(document)
    proof = dict(item=item, revision=revision, action=action, day=day,
                 country=country, subdivision=subdivision)
    if item != document['item'] or day < document['effective_from']:
        return dict(proof, status='review_required', reason='policy_not_effective')
    if document['review_expires'] and day > document['review_expires']:
        return dict(proof, status='review_required', reason='review_expired')
    if accepted_revision is not None and accepted_revision != revision:
        return dict(proof, status='review_required', reason='policy_changed_after_acceptance')
    rule = document['rules'][action]
    mode = rule['mode']
    if mode == 'pending':
        return dict(proof, status='review_required', reason='compliance_pending')
    if mode == 'unrestricted':
        return dict(proof, status='eligible')
    if (not isinstance(country, str) or not re.fullmatch('[A-Z]{2}', country)
            or subdivision is not None and (not isinstance(subdivision, str)
               or not re.fullmatch('[A-Z0-9]{1,3}', subdivision))):
        return dict(proof, status='review_required', reason='destination_missing')
    scopes = rule['jurisdictions']
    specific = country + '-' + subdivision if subdivision else None
    if country not in scopes and specific is None and any(scope.startswith(country + '-') for scope in scopes):
        return dict(proof, status='review_required', reason='subdivision_missing')
    included = country in scopes or specific in scopes
    if included != (mode == 'include'):
        return dict(proof, status='ineligible', reason='destination_outside_policy')
    return dict(proof, status='eligible')


def evaluate_cart(lines, action, country, subdivision, day):
    return [evaluate(item, policy, action, country, subdivision, day) for item, policy in lines]


def verify_dispatch(item, current, accepted, action, country, subdivision, day):
    """Validate a previously authenticated geographic receipt at physical handoff."""
    if action not in ('shipping', 'delivery', 'pickup'):
        raise ValueError('Physical fulfillment method required')
    if not accepted or accepted.get('status') != 'eligible' or not accepted.get('revision'):
        return dict(status='review_required', reason='missing_accepted_eligibility')
    if (accepted.get('item'), accepted.get('action'), accepted.get('country'),
            accepted.get('subdivision')) != (item, action, country, subdivision):
        return dict(status='review_required', reason='fulfillment_destination_changed')
    return evaluate(item, current, action, country, subdivision, day, accepted_revision=accepted['revision'])
