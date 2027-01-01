"""Rules for collecting one order's payment when an attempt can fail, repeat or lose its answer.

Pure functions over the attempts of one order. The caller stores the attempts and runs each step under the order's
lock. The ordered tender is never rewritten: an order placed as cash on delivery and paid by card has one card attempt.
"""
from decimal import Decimal

from orders import match_capture, money

OPEN = ('requested', 'unknown')       # money may still move
CLOSED = ('declined', 'canceled')     # the processor confirmed that no money moved
FIELDS = {'attempt_id', 'tender', 'processor', 'environment', 'merchant_id', 'amount', 'currency', 'order_revision',
          'tax_sha256', 'operator'}


class AttemptRefused(ValueError):
    """Collecting now could take the money twice or take the wrong amount."""


def state(attempts):
    """outstanding, pending, review or verified."""
    states = [row['state'] for row in attempts]
    if 'review' in states or states.count('captured') > 1:
        return 'review'
    if 'captured' in states:
        return 'verified'
    return 'pending' if any(value in OPEN for value in states) else 'outstanding'


def may_hand_over(attempts):
    return state(attempts) == 'verified'


def start(attempts, attempt, due):
    """Add an attempt for exactly what is due. Repeating the same attempt changes nothing."""
    if set(attempt) != FIELDS or attempt['tender'] not in ('card', 'cash') or not all(
            isinstance(attempt[name], str) and attempt[name].strip() for name in ('attempt_id', 'operator')):
        raise ValueError('Complete payment attempt required')
    account = [attempt[name] for name in ('processor', 'environment', 'merchant_id')]
    if (attempt['tender'] == 'card') != all(account) or attempt['tender'] == 'cash' and any(account):
        raise ValueError('A card attempt names its merchant account and a cash attempt has none')
    for row in attempts:
        if row['attempt_id'] == attempt['attempt_id']:
            if {name: row[name] for name in FIELDS} != attempt:
                raise AttemptRefused('The attempt ID was used for something else')
            return attempts
    if due['status'] not in ('pending', 'on-hold', 'processing') or not due.get('tax_sha256'):
        raise AttemptRefused('The order is not ready for payment')
    if any(attempt[name] != due[name] for name in ('currency', 'order_revision', 'tax_sha256')) \
            or Decimal(money(attempt['amount'])) != Decimal(money(due['total'])) or Decimal(money(due['total'])) <= 0:
        raise AttemptRefused('The order, its tax or the amount changed')
    if state(attempts) != 'outstanding':
        raise AttemptRefused('An earlier attempt is paid, open or needs review')
    return [*attempts, dict(attempt, state='requested', payment_id=None)]


def _replace(attempts, attempt_id, **change):
    if attempt_id not in [row['attempt_id'] for row in attempts]:
        raise ValueError('Unknown payment attempt')
    return [dict(row, **change) if row['attempt_id'] == attempt_id else row for row in attempts]


def lost(attempts, attempt_id):
    """The answer did not arrive. Only the processor can say what happened."""
    row, = [row for row in _replace(attempts, attempt_id) if row['attempt_id'] == attempt_id]
    return _replace(attempts, attempt_id, state='unknown') if row['state'] == 'requested' else attempts


def closed(attempts, attempt_id, outcome, *, processor_read):
    """Record that no money moved. A screen message or a timeout is not enough."""
    if outcome not in CLOSED or processor_read is not True:
        raise ValueError('The processor must confirm that no payment was taken')
    row, = [row for row in _replace(attempts, attempt_id) if row['attempt_id'] == attempt_id]
    # A late decline never undoes a payment.
    return _replace(attempts, attempt_id, state=outcome) if row['state'] in OPEN else attempts


def captured(attempts, attempt_id, order, evidence):
    """Record verified card evidence. Money found where none was expected goes to review, never out of sight."""
    row, = [row for row in _replace(attempts, attempt_id) if row['attempt_id'] == attempt_id]
    if row['tender'] != 'card' or [evidence.get('processor'), evidence.get('provider_environment'), evidence.get(
            'merchant_id')] != [row['processor'], row['environment'], row['merchant_id']]:
        raise ValueError('Evidence belongs to another merchant account')
    paid = dict(order, payment_processor=row['processor'], processor_payment_id=evidence['payment_id'])
    match_capture(paid, evidence, row['processor'])
    if Decimal(money(evidence['captured_amount'])) != Decimal(money(row['amount'])) or evidence['currency'] != row['currency']:
        raise ValueError('Capture differs from the approved amount')
    if row['state'] in ('captured', 'review') and row['payment_id'] == evidence['payment_id']:
        return attempts
    others = [other for other in attempts if other['attempt_id'] != attempt_id]
    twice = any(other['state'] in (*OPEN, 'captured', 'review') or other['payment_id'] == evidence['payment_id']
                for other in others)
    if row['payment_id'] not in (None, evidence['payment_id']):
        # Keep the first payment and show that a second one exists.
        return _replace(attempts, attempt_id, state='review', second_payment_id=evidence['payment_id'])
    return _replace(attempts, attempt_id, state='review' if twice else 'captured', payment_id=evidence['payment_id'])


def received(attempts, attempt_id, receipt_id):
    """Record the operator's cash receipt. MushroomProcess owns that receipt."""
    row, = [row for row in _replace(attempts, attempt_id) if row['attempt_id'] == attempt_id]
    if row['tender'] != 'cash' or not isinstance(receipt_id, str) or not receipt_id.strip():
        raise ValueError('Cash receipt required')
    if row['state'] == 'captured' and row['payment_id'] == receipt_id:
        return attempts
    if row['state'] != 'requested':
        raise AttemptRefused('The cash attempt is not open')
    return _replace(attempts, attempt_id, state='captured', payment_id=receipt_id)
