"""Complete delivered paid Woo orders under the reviewed standing policies.

Runs inside the notifications worker. Each order needs matching admitted payment evidence and a receipt for every
package. A card order also needs a Clover read made just before signing. A cash order needs the receipt that
ERPNext has posted. Refunded, disputed and excepted orders stay with the
operator. The notification ledger and the Woo order receipt are the record.
"""
from functools import partial

import completion_policy
import shipment_notifications as notifications
from completion_clearance import CASH_SCOPE, PAID_SCOPE, authorize_cash_policy, authorize_paid_policy, cash_key, paid_key

DELIVERED = ('recorded', 'duplicate', 'reconciled_delivered')


def complete(db, snap, remote, *, policy, origin, cutoff_iso, deliver, reconcile, now=None,
             authorize=authorize_paid_policy, scope=PAID_SCOPE, key=paid_key, reference='processor_payment_id',
             check='paid_completion_check'):
    """Complete one order, or say what it is waiting for. Returns a redacted outcome."""
    order_id = snap['order_id']
    out = partial(dict, order_id=order_id)
    try:
        completion_policy.require_current(policy, now)
    except completion_policy.PolicyInactive as reason:
        return out(completion='waiting', reason=str(reason))
    if str(order_id) in policy['exceptions']:
        return out(completion='waiting', reason='policy_exception')
    if notifications.datetime.fromisoformat(snap['order_created_at'].replace('Z', '+00:00')) < policy['start']:
        return out(completion='waiting', reason='policy_order_predates')
    if not snap.get('payment_digest') or not snap.get(reference):
        return out(completion='review', reason='payment_evidence_required')
    event, sent, completion = notifications.ready_completion(snap, remote, cutoff_iso)
    if event is None:
        return out(completion='waiting', reason='delivery_or_package_receipts')
    if remote.get(check) != completion_policy.site_check(policy['policy_id'], key(), scope):
        return out(completion='waiting', reason='woo_policy_not_ready')
    try:
        clearance = authorize(event, remote['order_number'], snap[reference], snap['total'],
                              origin, sent, policy=policy)
    except (ValueError, KeyError):
        return out(completion='review', reason='payment_review')
    except (OSError, RuntimeError):
        return out(completion='retry', reason='clover_unavailable')

    def send(target, payload):
        if payload != event:
            raise notifications.NotificationBlocked('Completion changed after the payment check')
        return deliver(target, dict(payload, clearance=clearance))

    try:
        result = notifications.dispatch_notification(
            db, completion, 'order_completed', cutoff_iso=cutoff_iso, deliver=send, reconcile=reconcile,
            enabled=True, require_order_created_at=True)
    except (notifications.NotificationBlocked, notifications.WooConflict):
        return out(completion='review', reason='woo_refused')
    except (OSError, RuntimeError):
        return out(completion='retry', reason='woo_unavailable')
    if result['status'] in DELIVERED:
        return out(completion='completed')
    if result['status'] == 'completion_conflict':
        return out(completion='review', reason='completion_conflict')
    return out(completion='retry', reason='woo_response_uncertain')


complete_cash = partial(complete, authorize=authorize_cash_policy, scope=CASH_SCOPE, key=cash_key,
                        reference='cash_receipt_id', check='cash_completion_check')
