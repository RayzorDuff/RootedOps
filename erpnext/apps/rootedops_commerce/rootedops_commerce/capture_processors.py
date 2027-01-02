"""Which card processors ERPNext accepts captures from, and where each one clears.

Clover keeps its settings and receipt identities. Another processor posts only when site_config
`commerce_capture_processors` and the routine policy's `processors` both name the same merchant and clearing account.
Without them nothing changes.
"""
import re

LEGACY = 'clover'
RESERVED = (LEGACY, 'cash', 'manual_unpaid', 'no_payment_required')
NAME = re.compile(r'[a-z][a-z0-9_]{1,31}')
FIELDS = {'enabled', 'merchant_id', 'environment', 'reference_type', 'evidence_hmac', 'company', 'clearing_account'}


def additional(conf):
    """Reviewed processors other than Clover. Each has its own evidence key and clearing account."""
    configured = conf.get('commerce_capture_processors') or {}
    if not isinstance(configured, dict):
        raise ValueError('commerce_capture_processors must map processors to settings')
    legacy = conf.get('commerce_clover_capture_pilot') or {}
    cash = conf.get('commerce_cash_accounting') or {}
    routine = conf.get('commerce_routine_order') or {}
    keys = [legacy.get('evidence_hmac'), cash.get('evidence_hmac')]
    accounts = [legacy.get('clearing_account'), routine.get('clearing_account'),
                (routine.get('cash') or {}).get('cash_account')]
    for name, row in configured.items():
        if (not NAME.fullmatch(name) or name in RESERVED or not isinstance(row, dict) or set(row) != FIELDS
                or type(row['enabled']) is not bool or row['environment'] not in ('sandbox', 'production')
                or any(not isinstance(row[key], str) or not row[key].strip() for key in FIELDS - {'enabled'})
                or len(row['evidence_hmac']) < 32 or row['evidence_hmac'] in keys
                or row['clearing_account'] in accounts):
            raise ValueError('Each capture processor needs complete settings, its own key and its own clearing account')
        keys.append(row['evidence_hmac'])
        accounts.append(row['clearing_account'])
    return configured


def admitted(processor, policy):
    """Whether the routine policy admits paid orders of this processor."""
    return processor == LEGACY or isinstance(processor, str) and processor not in RESERVED and processor in (
        policy.get('processors') or {})


def policy_account(processor, policy):
    """The merchant and clearing account that the routine policy approves for this processor."""
    row = policy if processor == LEGACY else (policy.get('processors') or {}).get(processor)
    if not isinstance(row, dict) or not row.get('merchant_id') or not row.get('clearing_account'):
        raise ValueError('The routine policy does not admit this processor')
    return row['merchant_id'], row['clearing_account']


def receipt_identity(data):
    """Clover receipts keep the identity they were stored under."""
    identity = [data['provider_environment'], data['merchant_id'], data['payment_id']]
    if data['processor'] == LEGACY:
        return 'clover_capture', identity
    return 'processor_capture', [data['processor'], *identity]
