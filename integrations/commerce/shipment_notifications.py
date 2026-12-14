"""Customer shipment notifications for physically confirmed readiness and actual carrier handover (#255).

Two strictly distinct milestones:
- `ready_for_pickup`: packed box with valid production/manual postage and
  physically confirmed usable label (`print_state == 'confirmed'`). Explicitly
  notes that tracking may not update until carrier acceptance.
- `carrier_handover`: actual confirmed carrier custody (`handoff_at` set).
  Never triggered merely by scheduled pickup or label purchase.

Durable per-(shipment_id, milestone, tracking_number) idempotency prevents
duplicate notifications across refreshes, retries, reprints, or restores, and
refuses to notify historical shipments prior to the configured cutoff.
"""
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3

MILESTONES = ('ready_for_pickup', 'carrier_handover')
TRACKING_PATTERNS = {
    'USPS': (re.compile(r'^[A-Z0-9]{10,34}$'), 'https://tools.usps.com/go/TrackConfirmAction?tLabels={tracking}'),
    'UPS': (re.compile(r'^1Z[A-Z0-9]{16}$'), 'https://www.ups.com/track?tracknum={tracking}'),
    'FEDEX': (re.compile(r'^[0-9]{12,22}$'), 'https://www.fedex.com/fedextrack/?trknbr={tracking}'),
}


class NotificationBlocked(ValueError):
    """Raised when a shipment milestone is ineligible or unsafe to notify."""


def tracking_url(carrier: str, tracking_number: str) -> str:
    code = (carrier or '').strip().upper()
    num = (tracking_number or '').strip().upper()
    if code not in TRACKING_PATTERNS:
        raise NotificationBlocked(f'Unsupported carrier for tracking URL: {carrier}')
    pattern, template = TRACKING_PATTERNS[code]
    if not pattern.fullmatch(num):
        raise NotificationBlocked('Invalid tracking number format')
    return template.format(tracking=num)


def validate_milestone_evidence(shipment: dict, milestone: str, *, cutoff_iso: str) -> dict:
    """Validate persisted physical evidence before constructing a customer notification."""
    if milestone not in MILESTONES:
        raise NotificationBlocked(f'Unsupported milestone: {milestone}')
    if shipment.get('cancelled') or shipment.get('refunded'):
        raise NotificationBlocked('Cancelled or refunded shipment cannot notify')
    if shipment.get('postage_mode') not in ('production', 'manual'):
        raise NotificationBlocked('Valid production or manual postage evidence required')
    if shipment.get('print_state') != 'confirmed':
        raise NotificationBlocked('Physically confirmed usable label required')
    event_at = shipment.get('handoff_at') if milestone == 'carrier_handover' else shipment.get('print_confirmed_at')
    if not event_at:
        raise NotificationBlocked(f'Missing persisted timestamp for {milestone}')
    if datetime.fromisoformat(event_at.replace('Z', '+00:00')) < datetime.fromisoformat(cutoff_iso.replace('Z', '+00:00')):
        raise NotificationBlocked('Historical shipment precedes notification cutoff')
    recipient = (shipment.get('billing_email') or '').strip()
    if not recipient or '@' not in recipient or ' ' in recipient:
        raise NotificationBlocked('Verified billing/customer contact email required')
    items = shipment.get('box_contents') or []
    if not items:
        raise NotificationBlocked('Explicit box contents required for shipment notification')
    url = tracking_url(shipment.get('carrier', ''), shipment.get('tracking_number', ''))
    return dict(
        shipment_id=str(shipment['shipment_id']),
        order_id=str(shipment['order_id']),
        milestone=milestone,
        carrier=shipment['carrier'].strip().upper(),
        service=str(shipment.get('service') or '').strip(),
        tracking_number=shipment['tracking_number'].strip().upper(),
        tracking_url=url,
        recipient_email=recipient,
        partial_shipment=bool(shipment.get('partial_shipment', False)),
        box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
        event_at=event_at,
    )


def render_notification(evidence: dict) -> dict:
    """Render deterministic transactional email payload without leaking internal IDs."""
    contents_lines = '\n'.join(f"- {item['quantity']}x {item['name']}" for item in evidence['box_contents'])
    scope = 'Part of your order' if evidence['partial_shipment'] else 'Your order'
    if evidence['milestone'] == 'ready_for_pickup':
        subject = f"Order #{evidence['order_id']} is packed and ready for carrier pickup"
        body = (
            f"{scope} (#{evidence['order_id']}) is packed with a confirmed shipping label and ready for "
            f"{evidence['carrier']} ({evidence['service']}) pickup or drop-off.\n\n"
            f"Shipment reference: {evidence['shipment_id']}\n"
            f"Tracking number: {evidence['tracking_number']}\n"
            f"Track package: {evidence['tracking_url']}\n"
            f"Note: Carrier tracking may not update until {evidence['carrier']} scans the package into custody.\n\n"
            f"Items in this package:\n{contents_lines}\n"
        )
    else:
        subject = f"Order #{evidence['order_id']} has been handed off to {evidence['carrier']}"
        body = (
            f"{scope} (#{evidence['order_id']}) has been confirmed in {evidence['carrier']} "
            f"({evidence['service']}) custody.\n\n"
            f"Shipment reference: {evidence['shipment_id']}\n"
            f"Tracking number: {evidence['tracking_number']}\n"
            f"Track package: {evidence['tracking_url']}\n\n"
            f"Items in this package:\n{contents_lines}\n"
        )
    digest = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
    return dict(
        to=evidence['recipient_email'],
        subject=subject,
        body=body,
        idempotency_key=f"{evidence['shipment_id']}:{evidence['milestone']}:{evidence['tracking_number']}",
        evidence_sha256=digest,
    )


def init_ledger(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS shipment_notifications (
            idempotency_key TEXT PRIMARY KEY,
            shipment_id TEXT NOT NULL,
            order_id TEXT NOT NULL,
            milestone TEXT NOT NULL,
            tracking_number TEXT NOT NULL,
            evidence_sha256 TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('sending', 'sent', 'ambiguous', 'failed')),
            provider_message_id TEXT,
            updated_at TEXT NOT NULL
        )
    """)


def dispatch_notification(db: sqlite3.Connection, shipment: dict, milestone: str, *,
                          cutoff_iso: str, sender, enabled: bool = False) -> dict:
    """Idempotently dispatch one milestone notification through *sender* (fail-closed when disabled)."""
    if not enabled:
        raise NotificationBlocked('Customer shipment notifications are disabled')
    evidence = validate_milestone_evidence(shipment, milestone, cutoff_iso=cutoff_iso)
    message = render_notification(evidence)
    key = message['idempotency_key']
    now = datetime.now(timezone.utc).isoformat()
    init_ledger(db)
    existing = db.execute(
        'SELECT state, provider_message_id FROM shipment_notifications WHERE idempotency_key=?', (key,)
    ).fetchone()
    if existing:
        state, msg_id = existing
        if state == 'sent':
            return dict(status='duplicate', idempotency_key=key, provider_message_id=msg_id)
        if state in ('sending', 'ambiguous'):
            # Ambiguous delivery must be reviewed before resending to avoid customer duplicates.
            return dict(status='ambiguous_review_required', idempotency_key=key, provider_message_id=msg_id)
    with db:
        db.execute(
            """INSERT INTO shipment_notifications
               (idempotency_key, shipment_id, order_id, milestone, tracking_number, evidence_sha256, state, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, 'sending', ?)
               ON CONFLICT(idempotency_key) DO UPDATE SET state='sending', updated_at=excluded.updated_at""",
            (key, evidence['shipment_id'], evidence['order_id'], milestone,
             evidence['tracking_number'], message['evidence_sha256'], now),
        )
    try:
        provider_id = sender(message)
    except TimeoutError:
        with db:
            db.execute("UPDATE shipment_notifications SET state='ambiguous', updated_at=? WHERE idempotency_key=?",
                       (datetime.now(timezone.utc).isoformat(), key))
        return dict(status='ambiguous_review_required', idempotency_key=key, provider_message_id=None)
    except Exception:
        with db:
            db.execute("UPDATE shipment_notifications SET state='failed', updated_at=? WHERE idempotency_key=?",
                       (datetime.now(timezone.utc).isoformat(), key))
        raise
    with db:
        db.execute(
            "UPDATE shipment_notifications SET state='sent', provider_message_id=?, updated_at=? WHERE idempotency_key=?",
            (str(provider_id), datetime.now(timezone.utc).isoformat(), key),
        )
    return dict(status='sent', idempotency_key=key, provider_message_id=str(provider_id))
