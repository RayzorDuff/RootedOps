"""Short-lived, single-order completion clearance.

``authorize`` needs current Clover and acquirer evidence for a paid order and stays operator-run. The
zero-balance scope is separate, has its own key and never carries or implies payment evidence. It is signed
for one reviewed exception, or for an order that matches the reviewed standing policy.
"""
import hashlib
import hmac
import json
import os
import re
import time

from clover_sandbox import CloverSandboxEvidence, get_charge, get_payment


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('Conflicting review fields')
    return result


def _current(record):
    # Any adverse signal vetoes the independent acquirer review.
    if record.get('refunds', {}).get('elements', []) != []:
        raise ValueError('Refund review required')
    for field in ('disputed', 'chargeback', 'voided', 'refunded', 'reversed'):
        if record.get(field, False) is not False:
            raise ValueError('Adverse payment signal')
    for field in ('dispute', 'disputes', 'chargebacks', 'chargebackStatus', 'disputeStatus', 'dispute_status', 'chargeback_status'):
        if field in record and record[field] not in (None, [], {'elements': []}):
            raise ValueError('Additional processor review required')
    return record


def _current_payment(event, number, payment_id, total):
    """Read this payment from Clover now. A refund, void, reversal or dispute signal refuses."""
    identity = '|'.join((payment_id, 'USD', total))
    if hashlib.sha256(identity.encode()).hexdigest() != event['payment_digest']:
        raise ValueError('Payment identity changed')
    merchant, token = os.environ['CLOVER_LIVE_MERCHANT_ID'], os.environ['CLOVER_LIVE_PLATFORM_TOKEN']
    if not token:
        raise ValueError('Independent merchant payment required')
    order = dict(site_key='danks.store', external_order_id=event['order_id'], payment_processor='clover',
                 processor_payment_id=payment_id, total=total, currency='USD', refunds=[])
    client = CloverSandboxEvidence(site_key=order['site_key'], merchant_id=merchant, enabled=True,
        production=True, private_key=os.environ['CLOVER_LIVE_PRIVATE_KEY'], platform_token=token,
        transport=lambda i, k: _current(get_charge(i, k, production=True)),
        payment_transport=lambda *args: _current(get_payment(*args)))
    proof = client.evidence(order, reviewed_order={'id': event['order_id'], 'number': number})
    if proof.get('capture_verification') != 'matching_merchant_payment_auth_closed':
        raise ValueError('Independent merchant payment required')


PAID_SCOPE = 'standing-clover-v1'
CASH_SCOPE = 'standing-cash-v1'
KEY_NAMES = ('ROOTEDOPS_COMPLETION_KEY', 'ROOTEDOPS_ZERO_BALANCE_KEY', 'ROOTEDOPS_PAID_COMPLETION_KEY',
             'ROOTEDOPS_CASH_COMPLETION_KEY')


def _separate_key(name, label):
    """Each scope has its own key, so each scope can be withdrawn alone."""
    key = os.environ.get(name, '')
    if not re.fullmatch('[0-9a-f]{64}', key) or key in [os.environ.get(other) for other in KEY_NAMES if other != name]:
        raise ValueError(f'A separate {label} completion key is required')
    return key


def paid_key():
    return _separate_key('ROOTEDOPS_PAID_COMPLETION_KEY', 'paid')


def cash_key():
    return _separate_key('ROOTEDOPS_CASH_COMPLETION_KEY', 'cash')


def authorize_paid_policy(event, number, payment_id, total, origin, terminal_sent, *, policy, suppress_email=False):
    """Clear one paid order under the reviewed standing policy, on Clover evidence read now.

    No acquirer dispute review is claimed: a dispute that Clover does not report on the payment is handled as
    an exception by the operator.
    """
    key = paid_key()
    if (origin != 'https://dankmushrooms.net' or not re.fullmatch(r'(0|[1-9][0-9]*)\.\d{2}', str(total))
            or total == '0.00' or not payment_id or not str(number).strip()):
        raise ValueError('Current single-order paid evidence required')
    _current_payment(event, number, payment_id, total)
    return _signed(dict(scope=PAID_SCOPE, policy=policy['policy_id'], policy_sha256=policy['sha256'],
                        merchant=os.environ['CLOVER_LIVE_MERCHANT_ID'], origin=origin, number=number,
                        checked_at=int(time.time()), terminal_email_sent=terminal_sent, event=event,
                        **(dict(suppress_email=True) if suppress_email else {})), key)


def cash_digest(receipt_id, total):
    """Names the cash receipt, so it can never match a card transaction or an unpaid order."""
    return hashlib.sha256(f'cash:{receipt_id}|USD|{total}'.encode()).hexdigest()


def authorize_cash_policy(event, number, receipt_id, total, origin, terminal_sent, *, policy, suppress_email=False):
    """Clear one order paid in cash under the reviewed standing policy.

    The caller has just matched the receipt to the cash payment that MushroomProcess linked to ERPNext.
    No processor evidence exists, and none is claimed.
    """
    key = cash_key()
    if (origin != 'https://dankmushrooms.net' or not re.fullmatch(r'(0|[1-9][0-9]*)\.\d{2}', str(total))
            or total == '0.00' or not re.fullmatch('[0-9a-f-]{36}', str(receipt_id)) or not str(number).strip()
            or event['payment_digest'] != cash_digest(receipt_id, total)):
        raise ValueError('Current single-order cash evidence required')
    return _signed(dict(scope=CASH_SCOPE, policy=policy['policy_id'], policy_sha256=policy['sha256'],
                        receipt_id=receipt_id, origin=origin, number=number, checked_at=int(time.time()),
                        terminal_email_sent=terminal_sent, event=event,
                        **(dict(suppress_email=True) if suppress_email else {})), key)


def authorize(event, review, origin, terminal_sent):
    merchant = os.environ['CLOVER_LIVE_MERCHANT_ID']
    key = os.environ['ROOTEDOPS_COMPLETION_KEY']
    token = os.environ['CLOVER_LIVE_PLATFORM_TOKEN']
    if (not token or not re.fullmatch('[0-9a-f]{64}', key)
            or origin != 'https://dankmushrooms.net'
            or set(review) != {'order_id', 'number', 'merchant', 'payment_id', 'total', 'currency',
                               'checked_at', 'source', 'reviewer', 'reference', 'dispute', 'chargeback',
                               'evidence_sha256', 'terminal_email_sent'}
            or review['merchant'] != merchant or review['order_id'] != event['order_id']
            or review['evidence_sha256'] != event['evidence_sha256']
            or review['terminal_email_sent'] is not terminal_sent
            or review['source'] != 'acquirer_dispute_manager'
            or review['dispute'] != 'clear' or review['chargeback'] != 'clear'
            or not all(isinstance(review[k], str) and review[k].strip() for k in ('reviewer', 'reference'))
            or type(review['checked_at']) is not int or not 0 <= time.time() - review['checked_at'] < 300
            or review['currency'] != 'USD' or not re.fullmatch(r'(0|[1-9][0-9]*)\.\d{2}', review['total'])
            or review['total'] == '0.00'):
        raise ValueError('Current single-order review required')
    _current_payment(event, review['number'], review['payment_id'], review['total'])
    claims = dict(scope='reviewed-clover-v1', merchant=merchant, origin=origin, number=review['number'],
                  checked_at=review['checked_at'], terminal_email_sent=terminal_sent,
                  review_sha256=hashlib.sha256(json.dumps(review, sort_keys=True).encode()).hexdigest(),
                  event=event)
    return _signed(claims, key)


ZERO_BALANCE_DIGEST = hashlib.sha256(b'|USD|0.00').hexdigest()


def zero_balance_key():
    """A key that can never sign the paid-order scope, so an unattended worker cannot complete a paid order."""
    key = os.environ.get('ROOTEDOPS_ZERO_BALANCE_KEY', '')
    if not re.fullmatch('[0-9a-f]{64}', key) or key == os.environ.get('ROOTEDOPS_COMPLETION_KEY'):
        raise ValueError('A separate zero-balance completion key is required')
    return key


def _zero_balance_claims(event, number, origin, terminal_sent, policy_id, **provenance):
    if (not isinstance(policy_id, str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{7,63}', policy_id)
            or not isinstance(number, str) or not number.strip() or event['payment_digest'] != ZERO_BALANCE_DIGEST):
        raise ValueError('Current single-order zero-balance evidence required')
    return dict(scope='zero-balance-v1', policy=policy_id, origin=origin, number=number,
                terminal_email_sent=terminal_sent, event=event, **provenance)


def authorize_zero_balance(event, review, origin, terminal_sent, *, policy):
    """Clear one reviewed exception whose verified total is 0.00 and which has no transaction.

    The caller has matched the order to the verified ERPNext zero-balance receipt in MushroomProcess, which
    is what makes ``payment_digest`` present in the event.
    """
    if (set(review) != {'order_id', 'number', 'policy', 'total', 'currency', 'checked_at', 'source',
                        'reviewer', 'reference', 'evidence_sha256', 'terminal_email_sent'}
            or review['policy'] != policy or review['order_id'] != event['order_id']
            or review['evidence_sha256'] != event['evidence_sha256']
            or review['terminal_email_sent'] is not terminal_sent
            or review['source'] != 'verified_zero_balance_receipt'
            or review['total'] != '0.00' or review['currency'] != 'USD'
            or not all(isinstance(review[k], str) and review[k].strip() for k in ('number', 'reviewer', 'reference'))
            or type(review['checked_at']) is not int or not 0 <= time.time() - review['checked_at'] < 300):
        raise ValueError('Current single-order zero-balance review required')
    return _signed(_zero_balance_claims(event, review['number'], origin, terminal_sent, policy,
                                        checked_at=review['checked_at'], basis='order_review',
                                        review_sha256=hashlib.sha256(json.dumps(review, sort_keys=True).encode()).hexdigest()),
                   zero_balance_key())


def authorize_zero_balance_policy(event, number, origin, terminal_sent, *, policy, suppress_email=False):
    """Clear one order under the reviewed standing policy. The evidence was checked immediately before."""
    return _signed(_zero_balance_claims(event, number, origin, terminal_sent, policy['policy_id'],
                                        checked_at=int(time.time()), basis='standing_policy',
                                        policy_sha256=policy['sha256'],
                                        **(dict(suppress_email=True) if suppress_email else {})), zero_balance_key())


def _signed(claims, key):
    body = json.dumps(claims, separators=(',', ':'), sort_keys=True, allow_nan=False)
    return dict(body=body, mac=hmac.new(key.encode(), body.encode(), 'sha256').hexdigest())
