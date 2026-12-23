"""Reviewed standing policy for completing Woo orders that need no payment.

The operator reviews and activates the policy once. Each order must still match all recorded evidence:
MushroomProcess checks it (migration 103), WooCommerce checks its own order and package receipts again, and
the signature is bound to one event. The policy never applies to an order with an amount to pay.
"""
from datetime import datetime, timezone
import hashlib
import json
import re

TREATMENTS = {'owner_distribution', 'promotional_expense'}
FIELDS = {'enabled', 'version', 'policy_id', 'treatments', 'reviewer', 'review_reference',
          'valid_from', 'valid_through', 'exceptions'}
MAX_DAYS = 366


class PolicyInactive(ValueError):
    """The policy is well formed but does not apply now."""


def _time(value, name):
    try:
        moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except (AttributeError, TypeError, ValueError):
        raise ValueError(f'zero_balance_completion.{name} must be an ISO-8601 time') from None
    if moment.tzinfo is None:
        raise ValueError(f'zero_balance_completion.{name} must include a time zone')
    return moment


def load(cfg):
    """The validated policy with its digest, or None when it is absent or disabled."""
    block = cfg.get('zero_balance_completion')
    if block is None:
        return None
    if not isinstance(block, dict) or set(block) - FIELDS or type(block.get('enabled')) is not bool:
        raise ValueError('zero_balance_completion has unknown or malformed fields')
    if not block['enabled']:
        return None
    if FIELDS - {'exceptions'} - set(block) or type(block['version']) is not int or block['version'] != 1:
        raise ValueError('zero_balance_completion is incomplete')
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{7,63}', str(block['policy_id'])):
        raise ValueError('zero_balance_completion.policy_id must be 8 to 64 lowercase letters, digits or hyphens')
    treatments = block['treatments']
    if not isinstance(treatments, list) or not treatments or len(set(treatments)) != len(treatments) \
            or set(treatments) - TREATMENTS:
        raise ValueError('zero_balance_completion.treatments must name reviewed accounting treatments')
    for name in ('reviewer', 'review_reference'):
        if not isinstance(block[name], str) or not block[name].strip() or 'REPLACE' in block[name]:
            raise ValueError(f'zero_balance_completion.{name} is required')
    start, end = _time(block['valid_from'], 'valid_from'), _time(block['valid_through'], 'valid_through')
    if not start < end or (end - start).days > MAX_DAYS:
        raise ValueError(f'zero_balance_completion must be valid for at most {MAX_DAYS} days')
    exceptions = block.get('exceptions', {})
    if not isinstance(exceptions, dict) or not all(
            re.fullmatch('[1-9][0-9]*', str(order)) and isinstance(why, str) and why.strip()
            for order, why in exceptions.items()):
        raise ValueError('zero_balance_completion.exceptions must map order IDs to reasons')
    digest = hashlib.sha256(json.dumps(block, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return dict(block, exceptions=exceptions, start=start, end=end, sha256=digest)


def require_current(policy, now=None):
    now = now or datetime.now(timezone.utc)
    if not policy['start'] <= now < policy['end']:
        raise PolicyInactive('policy_not_current')


def order_issue(policy, order_id, created_at, treatment):
    """Why the policy does not cover this order, or None."""
    if str(order_id) in policy['exceptions']:
        return 'policy_exception'
    if datetime.fromisoformat(created_at.replace('Z', '+00:00')) < policy['start']:
        return 'policy_order_predates'
    if treatment not in policy['treatments']:
        return 'policy_treatment'
    return None


def site_check(policy_id, key):
    """What WooCommerce reports when it holds the same policy name and key. Reveals neither."""
    return hashlib.sha256(f'zero-balance-v1|{policy_id}|{key}'.encode()).hexdigest()
