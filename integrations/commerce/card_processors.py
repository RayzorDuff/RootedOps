"""Card processors besides Clover in the order worker.

`routine_order_policy.processors` maps a processor to its Woo gateway and merchant account. A processor also needs an
adapter in QUALIFIED, and MushroomProcess must say that it can match that processor's payments. Until both hold,
its orders stay held as before, and nothing is posted for them in ERPNext.
"""
import re

from payment_processors import ProcessorAdapter

LEGACY = 'clover'
RESERVED = (LEGACY, 'cash', 'manual_unpaid', 'no_payment_required')
NAME = re.compile(r'[a-z][a-z0-9_]{1,31}')
GATEWAY = re.compile(r'[a-z0-9][a-z0-9_-]{1,63}')
TAKEN_GATEWAYS = ('clover_payments', 'cod', 'ecwid_history')

# processor -> factory(site_key, merchant_id, environ) for adapters accepted for live payments. None is yet.
QUALIFIED = {}


def evidence_key_name(processor):
    return 'COMMERCE_CAPTURE_EVIDENCE_KEY_' + processor.upper()


def load(finance, site, environ):
    """The configured processors with their adapters and evidence keys. An incomplete entry stops the cycle."""
    configured = finance.get('processors') or {}
    if not isinstance(configured, dict):
        raise ValueError('routine_order_policy.processors must map processors to settings')
    result, gateways, secrets = {}, set(TAKEN_GATEWAYS), {
        value for name, value in environ.items() if name.endswith('_EVIDENCE_KEY')}
    for name, row in configured.items():
        if (not isinstance(name, str) or not NAME.fullmatch(name) or name in RESERVED
                or not isinstance(row, dict) or set(row) != {'gateway', 'merchant_id'}
                or not isinstance(row['gateway'], str) or not GATEWAY.fullmatch(row['gateway'])
                or row['gateway'] in gateways
                or not isinstance(row['merchant_id'], str) or not row['merchant_id'].strip()):
            raise ValueError('Each card processor needs its own gateway and merchant account')
        if name not in QUALIFIED:
            raise ValueError(f'{name} is not qualified for live payments')
        secret = environ.get(evidence_key_name(name), '')
        if len(secret) < 32 or secret in secrets:
            raise ValueError(f'{name} needs its own capture evidence key')
        adapter = QUALIFIED[name](site, row['merchant_id'], environ)
        if (not isinstance(adapter, ProcessorAdapter) or 'evidence' not in adapter.capabilities
                or (adapter.processor, adapter.merchant, adapter.environment)
                != (name, row['merchant_id'], 'production')):
            raise ValueError(f'{name} adapter differs from the routine financial policy')
        gateways.add(row['gateway'])
        secrets.add(secret)
        result[name] = dict(gateway=row['gateway'], adapter=adapter, secret=secret)
    return result


def matched_by_inventory(mp, processors):
    """Processors whose payments MushroomProcess can match. An installation without the function matches none.

    Asked before any order is admitted: ERPNext posts first, so a later refusal would leave a posted payment that
    the order ledger cannot record.
    """
    if not processors:
        return frozenset()
    with mp.connect() as db:
        if db.execute("SELECT to_regprocedure('public.mp_commerce_capture_processors()')").fetchone()[0] is None:
            return frozenset()
        accepted = db.execute('SELECT public.mp_commerce_capture_processors()').fetchone()[0]
    return frozenset(processors) & frozenset(accepted or ())


def for_order(processors, ready, mp, key):
    """Processors this order may use.

    An order admitted with another tender stays held when Woo changes its payment method: its cash may still be shown
    as due. An admitted order keeps its processor for later changes, such as a cancellation, after support ends.
    """
    if not processors:
        return {}
    with mp.connect() as db:
        prior = (mp.admitted_snapshot(db, key) or {}).get('payment_processor')
    return {name: row for name, row in processors.items()
            if prior == name or name in ready and prior in (None, 'manual_unpaid')}
