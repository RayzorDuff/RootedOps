"""Cash orders under the routine policy.

An approved delivery or pickup method may be prepared before the customer pays. Every other cash order waits for
the operator's receipt. Only that receipt, recorded in MushroomProcess, is posted as payment in ERPNext.
"""
from datetime import datetime, timezone
import hmac
import json
import re
from time import monotonic

from customer_signals import ERPRequestError
from payment_reconciliation import post_and_verify

METHOD = re.compile(r'(?=[a-z0-9_-]{1,64}:)[a-z][a-z0-9]*(?:[_-][a-z0-9]+)*:[0-9]{1,10}')
DUE_LIMIT = 20
TIME_BUDGET = 45  # Seconds. The rest of the worker's run belongs to order admission.


def load_policy(config):
    """The methods whose cash orders may be prepared unpaid, or None while cash orders are off."""
    routine = config.get('routine_order_policy') or {}
    cash = routine.get('cash')
    if cash is None:
        return None
    methods = cash.get('deferred_methods') if isinstance(cash, dict) else None
    if (not isinstance(cash, dict) or set(cash) - {'enabled', 'deferred_methods', 'review_reference'}
            or type(cash.get('enabled')) is not bool or not isinstance(methods, list)
            or not all(isinstance(m, str) and METHOD.fullmatch(m) for m in methods)):
        raise ValueError('routine_order_policy.cash needs enabled and deferred_methods such as pickup_location:0')
    if not cash['enabled'] or config.get('cash_orders_enabled') is not True:
        return None
    if (not cash.get('review_reference') or not config.get('woo_origin') or routine.get('gift_only') is True
            or (config.get('channel_tax_policy') or {}).get('prepayment_required') is not True):
        raise ValueError('Cash orders need a review reference, woo_origin and verified checkout tax')
    return dict(methods=frozenset(methods), policy_id=routine['policy_id'])


def call(mp, function, value):
    import psycopg
    try:
        with mp.connect() as db:
            return db.execute(f'SELECT public.{function}(%s::jsonb)', (json.dumps(value),)).fetchone()[0]
    except psycopg.errors.RaiseException as error:
        raise ValueError('MushroomProcess refused the cash step') from error


def admit(mp, key, event, ledger, policy):
    """Release an approved unpaid order for preparation, or leave its stock held until cash is recorded."""
    if ledger.get('payment_entry'):
        return 'cash_accounted'
    method = event['channel_tax_evidence']['shipping_method']
    if event['status'] != 'processing' or method not in policy['methods']:
        return 'awaiting_cash_receipt'
    call(mp, 'mp_commerce_defer_cash', dict(
        site_key=key[1], external_order_id=key[2], shipping_method=method, policy_id=policy['policy_id'],
        erp_site=mp.erp_site, sales_order=ledger.get('sales_order')))
    return 'cash_deferred'


def evidence(row, site, policy):
    # One fixed time format, so that every retry signs the same receipt.
    received = datetime.fromisoformat(row['received_at'].replace('Z', '+00:00')).astimezone(timezone.utc).isoformat()
    return dict(provider='woocommerce', site_key=site, external_order_id=row['external_order_id'], processor='cash',
                state='received', verification='mp_operator_receipt', receipt_id=row['receipt_id'],
                amount=row['amount'], currency=row['currency'], received_at=received, operator=row['operator'],
                sales_order=row['sales_order'], source_revision=row['revision'], routine_policy_id=policy['policy_id'])


def error_code(error, step):
    """A code without exception text, which can hold customer data or credentials."""
    if not isinstance(error, ERPRequestError):
        return step + '_error'
    code = f'erp:{error.classification}'
    if error.missing:  # For example erp:permission:sales_invoice:submit
        code += ':' + error.missing[0].lower().replace(' ', '_')
    return code[:80]


def resume(mp, site, order_id, operator, reason):
    """Let the worker try a recorded receipt again now, after the cause was repaired. It records no new receipt."""
    return call(mp, 'mp_commerce_cash_resume', dict(
        site_key=site, external_order_id=order_id, operator=operator, reason=reason))


def post_receipts(mp, erp, site, policy, secret, woo):
    """Post each recorded receipt in ERPNext, then show it in WooCommerce. Every step can be repeated safely."""
    if not isinstance(secret, str) or len(secret) < 32:
        raise ValueError('Private cash evidence key required')
    with mp.connect() as db:
        rows = db.execute('SELECT public.mp_commerce_cash_due(%s,%s)', (site, DUE_LIMIT)).fetchone()[0]
    outcomes, deadline = [], monotonic() + TIME_BUDGET
    for row in rows:
        if monotonic() >= deadline:
            break
        receipt, step, status = row['receipt_id'], 'erp', None
        try:
            if row['erp_site'] != mp.erp_site:
                raise ValueError('ERP link belongs to another site')
            if not row['erp_references']:
                packet = evidence(row, site, policy)
                signature = hmac.digest(secret.encode(), json.dumps(packet, sort_keys=True, separators=(',', ':')).encode(),
                                        'sha256').hex()
                result = post_and_verify(erp, 'routine_cash', 'post_receipt', 'read_receipt',
                                         {'payload': json.dumps(packet), 'signature': signature}, routine=True)
                step = 'mp'
                status = call(mp, 'mp_commerce_cash_progress', dict(
                    receipt_id=receipt, step='erp', references=dict(result, erp_site=mp.erp_site)))
            if status != 'review':
                step = 'woo'
                woo('/orders/' + row['external_order_id'] + '/cash-receipt',
                    dict(receipt_id=receipt, amount=row['amount'], currency=row['currency']))
                call(mp, 'mp_commerce_cash_progress', dict(receipt_id=receipt, step='woo'))
                status = 'accounted'
        except Exception as error:
            code = error_code(error, step)
            call(mp, 'mp_commerce_cash_progress', dict(receipt_id=receipt, step='retry', error=code))
            status = code
            if getattr(error, 'retryable', False) or step == 'woo':
                outcomes.append(dict(order_id=row['external_order_id'], cash=status))
                break  # The other system may be unavailable. The other receipts wait for the next cycle.
        outcomes.append(dict(order_id=row['external_order_id'], cash=status))
    return outcomes
