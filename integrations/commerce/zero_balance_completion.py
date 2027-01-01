"""Complete delivered Woo orders that need no payment, under the reviewed standing policy.

Runs inside the notifications worker. MushroomProcess decides readiness from recorded evidence and keeps the
audit (migration 103). Nothing here creates or implies payment evidence, and an order with an amount to pay
never reaches this module.
"""
from functools import partial

import completion_policy
import shipment_notifications as notifications
from completion_clearance import authorize_zero_balance_policy, zero_balance_key

DELIVERED = ('recorded', 'duplicate', 'reconciled_delivered')


class Records:
    """MushroomProcess completion checks and audit, each call in its own transaction."""

    def __init__(self, connection, site):
        self.db, self.site = connection, site  # autocommit

    def available(self):
        return self.db.execute("""SELECT count(*) = 3 FROM (VALUES
            ('public.mp_commerce_completion_evidence(text,text)'), ('public.mp_commerce_record_completion(jsonb)'),
            ('public.mp_commerce_completion_status(text,text)')) f(name)
            WHERE to_regprocedure(name) IS NOT NULL
              AND has_function_privilege(to_regprocedure(name), 'EXECUTE')""").fetchone()[0]

    def evidence(self, order_id):
        return self.db.execute('SELECT public.mp_commerce_completion_evidence(%s, %s)', (self.site, order_id)).fetchone()[0]

    def current(self, order_id):
        rows = self.db.execute('SELECT public.mp_commerce_completion_status(%s, %s)', (self.site, order_id)).fetchone()[0]
        return rows[0] if rows else {}

    def save(self, order_id, state, *, reason=None, policy=None, evidence_sha256=None, reviewer=None, reference=None):
        from psycopg.types.json import Jsonb
        packet = dict(provider='woocommerce', site_key=self.site, external_order_id=order_id, state=state, reason=reason,
                      evidence_sha256=evidence_sha256, reviewer=reviewer, reference=reference,
                      policy_id=policy and policy['policy_id'], policy_sha256=policy and policy['sha256'])
        return self.db.execute('SELECT public.mp_commerce_record_completion(%s)', (Jsonb(packet),)).fetchone()[0]


def complete(db, records, snap, remote, *, policy, origin, cutoff_iso, deliver, reconcile, now=None,
             authorize=authorize_zero_balance_policy):
    """Complete one order, or say what it is waiting for. Returns a redacted outcome."""
    order_id = snap['order_id']
    out = partial(dict, order_id=order_id)
    current = records.current(order_id)

    def wait(reason):
        if current.get('state') != 'completed':
            records.save(order_id, 'waiting', reason=reason, policy=policy)
        return out(completion='waiting', reason=reason)

    def review(reason, digest=None):
        records.save(order_id, 'review', reason=reason, policy=policy, evidence_sha256=digest)
        return out(completion='review', reason=reason)

    def completed(digest):
        records.save(order_id, 'completed', policy=policy, evidence_sha256=digest)
        return out(completion='completed')

    if remote.get('order_status') == 'completed':
        # A lost reply is settled from the Woo receipt. Nothing is sent again.
        outcome = notifications.saved_completion(db, order_id, remote, True)
        if current.get('state') in ('authorized', 'review') and outcome in ('already_completed', 'local_claim_repaired'):
            receipt = remote['events'][f'order:{order_id}:order_completed']['evidence_sha256']
            if receipt == current.get('evidence_sha256'):
                return completed(receipt)
            return out(completion='review', reason='completion_conflict')
        if outcome in ('already_completed', 'local_claim_repaired'):
            return out(completion='completed')
        return out(completion='review', reason=outcome)
    if current.get('state') == 'completed':
        return out(completion='review', reason='woo_status_changed_after_completion')
    if remote.get('completion_state') != 'pending':
        return review('woo_partial_completion')
    try:
        completion_policy.require_current(policy, now)
    except completion_policy.PolicyInactive as reason:
        return wait(str(reason))
    checked = records.evidence(order_id)
    if checked.get('ready') is not True:
        return wait(checked.get('reason') or 'evidence_unavailable')
    issue = completion_policy.order_issue(policy, order_id, snap['order_created_at'], checked['evidence']['treatment'])
    if issue:
        return wait(issue)
    event, sent, completion = notifications.ready_completion(snap, remote, cutoff_iso)
    if event is None:
        return wait('woo_package_receipts')
    if remote.get('zero_balance_check') != completion_policy.site_check(policy['policy_id'], zero_balance_key()):
        return wait('woo_policy_not_ready')
    digest = event['evidence_sha256']
    if (current.get('state') == 'review' and current.get('evidence_sha256') == digest
            and current.get('policy_sha256') == policy['sha256']):
        # A refusal is not repeated until the evidence or the policy changes, or an administrator reviews it.
        return out(completion='review', reason=current.get('reason'))
    records.save(order_id, 'authorized', policy=policy, evidence_sha256=digest,
                 reviewer=policy['reviewer'], reference=policy['review_reference'])

    def send(target, payload):
        if payload != event:
            raise notifications.NotificationBlocked('Completion changed after the evidence check')
        return deliver(target, dict(payload, clearance=authorize(
            event, remote['order_number'], origin, sent, policy=policy)))

    try:
        result = notifications.dispatch_notification(
            db, completion, 'order_completed', cutoff_iso=cutoff_iso, deliver=send, reconcile=reconcile,
            enabled=True, require_order_created_at=True)
    except (notifications.NotificationBlocked, notifications.WooConflict):
        return review('woo_refused', digest)
    except (OSError, RuntimeError):
        return out(completion='retry', reason='woo_unavailable')
    if result['status'] in DELIVERED:
        return completed(digest)
    if result['status'] == 'completion_conflict':
        return review('completion_conflict', digest)
    return out(completion='retry', reason='woo_response_uncertain')
