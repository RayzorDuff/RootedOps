"""Short-lived, single-order Clover clearance for the reviewed recovery process only."""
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
    identity = '|'.join(review[k] for k in ('payment_id', 'currency', 'total'))
    if hashlib.sha256(identity.encode()).hexdigest() != event['payment_digest']:
        raise ValueError('Payment identity changed')
    order = dict(site_key='danks.store', external_order_id=event['order_id'], payment_processor='clover',
                 processor_payment_id=review['payment_id'], total=review['total'], currency='USD', refunds=[])
    client = CloverSandboxEvidence(site_key=order['site_key'], merchant_id=merchant, enabled=True,
        production=True, private_key=os.environ['CLOVER_LIVE_PRIVATE_KEY'], platform_token=token,
        transport=lambda i, k: _current(get_charge(i, k, production=True)),
        payment_transport=lambda *args: _current(get_payment(*args)))
    proof = client.evidence(order, reviewed_order={'id': event['order_id'], 'number': review['number']})
    if proof.get('capture_verification') != 'matching_merchant_payment_auth_closed':
        raise ValueError('Independent merchant payment required')
    claims = dict(scope='reviewed-clover-v1', merchant=merchant, origin=origin, number=review['number'],
                  checked_at=review['checked_at'], terminal_email_sent=terminal_sent,
                  review_sha256=hashlib.sha256(json.dumps(review, sort_keys=True).encode()).hexdigest(),
                  event=event)
    body = json.dumps(claims, separators=(',', ':'), sort_keys=True, allow_nan=False)
    return dict(body=body, mac=hmac.new(key.encode(), body.encode(), 'sha256').hexdigest())
