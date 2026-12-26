"""Reviewed standing policies for completing Woo orders without a per-order command.

The operator reviews and activates the policy once. Each order must still match all recorded evidence:
MushroomProcess checks it (migration 103), WooCommerce checks its own order and package receipts again, and
the signature is bound to one event. The zero-balance policy never applies to an order with an amount to pay;
paid orders need their own policy (paid_completion) and current Clover evidence for each order. Orders paid in
cash also need their own policy (cash_completion) and the recorded receipt.
"""
from datetime import datetime, timezone
import hashlib
import json
import re

TREATMENTS = {'owner_distribution', 'promotional_expense'}
FIELDS = {'enabled', 'version', 'policy_id', 'treatments', 'reviewer', 'review_reference',
          'valid_from', 'valid_through', 'exceptions', 'review_due'}


class PolicyInactive(ValueError):
    """The policy is well formed but does not apply now."""


PAID_FIELDS = FIELDS - {'treatments'}


def _time(value, name, block_name='zero_balance_completion'):
    try:
        moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except (AttributeError, TypeError, ValueError):
        raise ValueError(f'{block_name}.{name} must be an ISO-8601 time') from None
    if moment.tzinfo is None:
        raise ValueError(f'{block_name}.{name} must include a time zone')
    return moment


def _load(cfg, key, fields):
    """The validated policy block with its digest, or None when it is absent or disabled."""
    block = cfg.get(key)
    if block is None:
        return None
    if not isinstance(block, dict) or set(block) - fields or type(block.get('enabled')) is not bool:
        raise ValueError(f'{key} has unknown or malformed fields')
    if not block['enabled']:
        return None
    if fields - {'exceptions', 'review_due'} - set(block) or type(block['version']) is not int or block['version'] != 1:
        raise ValueError(f'{key} is incomplete')
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{7,63}', str(block['policy_id'])):
        raise ValueError(f'{key}.policy_id must be 8 to 64 lowercase letters, digits or hyphens')
    if 'treatments' in fields:
        treatments = block['treatments']
        if not isinstance(treatments, list) or not treatments or len(set(treatments)) != len(treatments) \
                or set(treatments) - TREATMENTS:
            raise ValueError(f'{key}.treatments must name reviewed accounting treatments')
    for name in ('reviewer', 'review_reference'):
        if not isinstance(block[name], str) or not block[name].strip() or 'REPLACE' in block[name]:
            raise ValueError(f'{key}.{name} is required')
    start = _time(block['valid_from'], 'valid_from', key)
    # An explicit null stays in force until it is disabled or replaced.
    end = None if block['valid_through'] is None else _time(block['valid_through'], 'valid_through', key)
    if end is not None and not start < end:
        raise ValueError(f'{key}.valid_through must be later than valid_from')
    exceptions = block.get('exceptions', {})
    if not isinstance(exceptions, dict) or not all(
            re.fullmatch('[1-9][0-9]*', str(order)) and isinstance(why, str) and why.strip()
            for order, why in exceptions.items()):
        raise ValueError(f'{key}.exceptions must map order IDs to reasons')
    digest = hashlib.sha256(json.dumps(block, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return dict(block, exceptions=exceptions, start=start, end=end, sha256=digest)


def load(cfg):
    return _load(cfg, 'zero_balance_completion', FIELDS)


def load_paid(cfg):
    """Standing policy for paid Clover orders. It never covers an order without a payment."""
    return _load(cfg, 'paid_completion', PAID_FIELDS)


def load_cash(cfg):
    """Standing policy for orders paid in cash. It covers only a receipt that ERPNext has posted."""
    return _load(cfg, 'cash_completion', PAID_FIELDS)


def require_current(policy, now=None):
    now = now or datetime.now(timezone.utc)
    if now < policy['start'] or (policy['end'] is not None and now >= policy['end']):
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


def site_check(policy_id, key, scope='zero-balance-v1'):
    """What WooCommerce reports when it holds the same policy name and key. Reveals neither."""
    return hashlib.sha256(f'{scope}|{policy_id}|{key}'.encode()).hexdigest()
