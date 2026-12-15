"""Customer order and shipment communication lifecycle (#255 / #258 / Release B).

Six strictly distinct customer-facing milestones:
- `order_received`: acknowledges order intake (reusing standard WooCommerce receipt
  behavior where configured so payment emails are never duplicated).
- `preparing`: triggered ONLY when the first physical inventory unit is successfully
  assigned in MushroomProcess (`first_assigned_at`). Never triggered merely by
  reservation or payment receipt; idempotent per order so subsequent unit assignments
  never send duplicates.
- `packaged`: updates customer-facing fulfillment status/metadata when box preparation
  is complete (`preparation == 'ready'` with persisted units), handling partial orders
  and multiple boxes without duplicating ready-for-shipment email.
- `ready_for_pickup` (alias `ready_for_shipment`): packed box with valid production or
  manual postage, physically confirmed usable label (`print_state == 'confirmed'`), and
  (when required) scheduled carrier pickup or planned drop-off. Explicitly notes that
  carrier custody has not yet occurred and tracking may not update until carrier scan.
- `carrier_handover` (alias `shipped`): actual confirmed carrier custody (`handoff_at`).
  Never triggered merely by label purchase, label print, or scheduled pickup.
- `delivered`: verified delivery evidence (`delivered_at` + evidence). Never inferred
  from elapsed time; only marks whole WooCommerce order complete when all units are
  delivered.

Durable per-event idempotency prevents duplicate notifications across refreshes,
retries, reprints, pickup changes, or restores, and refuses to notify historical
shipments prior to the configured cutoff.
"""
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
import hashlib
import html
import json
import re
import smtplib
import sqlite3
from urllib.parse import quote

MILESTONES = (
    'order_received',
    'preparing',
    'packaged',
    'ready_for_pickup',
    'carrier_handover',
    'delivered',
)
MILESTONE_ALIASES = {
    'ready_for_shipment': 'ready_for_pickup',
    'shipped': 'carrier_handover',
}
TRACKING_PATTERNS = {
    'USPS': (re.compile(r'^[A-Z0-9]{10,34}$'), 'https://tools.usps.com/go/TrackConfirmAction?tLabels={tracking}'),
    'UPS': (re.compile(r'^1Z[A-Z0-9]{16}$'), 'https://www.ups.com/track?tracknum={tracking}'),
    'FEDEX': (re.compile(r'^[0-9]{12,22}$'), 'https://www.fedex.com/fedextrack/?trknbr={tracking}'),
}


class NotificationBlocked(ValueError):
    """Raised when an order or shipment milestone is ineligible or unsafe to notify."""


def normalize_milestone(milestone: str) -> str:
    return MILESTONE_ALIASES.get(milestone, milestone)


def tracking_url(carrier: str, tracking_number: str) -> str:
    code = (carrier or '').strip().upper()
    num = (tracking_number or '').strip().upper()
    if code not in TRACKING_PATTERNS:
        raise NotificationBlocked(f'Unsupported carrier for tracking URL: {carrier}')
    pattern, template = TRACKING_PATTERNS[code]
    if not pattern.fullmatch(num):
        raise NotificationBlocked('Invalid tracking number format')
    return template.format(tracking=num)


def _check_recipient(record: dict) -> str:
    recipient = (record.get('billing_email') or '').strip()
    if not recipient or '@' not in recipient or ' ' in recipient:
        raise NotificationBlocked('Verified billing/customer contact email required')
    return recipient


def _check_cutoff(event_at: str, cutoff_iso: str, label: str) -> str:
    if not event_at:
        raise NotificationBlocked(f'Missing persisted timestamp for {label}')
    if datetime.fromisoformat(event_at.replace('Z', '+00:00')) < datetime.fromisoformat(cutoff_iso.replace('Z', '+00:00')):
        raise NotificationBlocked('Historical shipment precedes notification cutoff')
    return event_at


def _check_order_cutoff(shipment: dict, cutoff_iso: str, *, required: bool = False) -> None:
    """Enforce historical order creation cutoff so pre-cutoff orders never notify on post-cutoff events."""
    order_created = (shipment.get('order_created_at') or shipment.get('source_created_gmt') or '').strip()
    if not order_created:
        if required:
            raise NotificationBlocked('Missing persisted order creation timestamp for cutoff check')
        return
    if datetime.fromisoformat(order_created.replace('Z', '+00:00')) < datetime.fromisoformat(cutoff_iso.replace('Z', '+00:00')):
        raise NotificationBlocked('Historical order precedes notification cutoff')


def validate_milestone_evidence(shipment: dict, milestone: str, *, cutoff_iso: str,
                                require_pickup_scheduled: bool = False,
                                require_order_created_at: bool = False) -> dict:
    """Validate persisted physical evidence before constructing a customer notification."""
    canonical = normalize_milestone(milestone)
    if canonical not in MILESTONES:
        raise NotificationBlocked(f'Unsupported milestone: {milestone}')
    if shipment.get('cancelled') or shipment.get('refunded'):
        raise NotificationBlocked('Cancelled or refunded shipment cannot notify')
    _check_order_cutoff(shipment, cutoff_iso, required=require_order_created_at or canonical == 'order_received')
    recipient = _check_recipient(shipment)
    order_id = str(shipment['order_id'])

    if canonical == 'order_received':
        event_at = _check_cutoff(shipment.get('order_created_at'), cutoff_iso, canonical)
        payment_mode = shipment.get('payment_mode')
        if payment_mode not in ('paid', 'zero_balance'):
            raise NotificationBlocked('Verified payment or zero-balance confirmation required')
        items = shipment.get('order_items') or shipment.get('box_contents') or []
        if not items:
            raise NotificationBlocked('Order items required for order receipt notification')
        return dict(
            shipment_id=f'ORDER-{order_id}',
            order_id=order_id,
            milestone=canonical,
            payment_mode=payment_mode,
            recipient_email=recipient,
            box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
            event_at=event_at,
            woo_native_receipt_handled=bool(shipment.get('woo_native_receipt_handled', True)),
        )

    if canonical == 'preparing':
        # Strictly requires first physical inventory assignment in MushroomProcess,
        # NEVER triggered merely by reservation or payment.
        if not shipment.get('first_assigned_unit_code'):
            raise NotificationBlocked('Physical inventory unit assignment required before preparing notification')
        event_at = _check_cutoff(shipment.get('first_assigned_at'), cutoff_iso, canonical)
        items = shipment.get('assigned_contents') or shipment.get('box_contents') or []
        if not items:
            raise NotificationBlocked('Assigned item details required for preparing notification')
        return dict(
            shipment_id=f'ORDER-{order_id}',
            order_id=order_id,
            milestone=canonical,
            recipient_email=recipient,
            partial_shipment=bool(shipment.get('partial_shipment', False)),
            box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
            event_at=event_at,
        )

    if canonical == 'packaged':
        if shipment.get('preparation') != 'ready':
            raise NotificationBlocked('Completed box preparation required before packaged status')
        event_at = _check_cutoff(shipment.get('packaged_at'), cutoff_iso, canonical)
        items = shipment.get('box_contents') or []
        if not items:
            raise NotificationBlocked('Explicit box contents required for packaged notification')
        return dict(
            shipment_id=str(shipment['shipment_id']),
            order_id=order_id,
            milestone=canonical,
            recipient_email=recipient,
            partial_shipment=bool(shipment.get('partial_shipment', False)),
            box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
            event_at=event_at,
            send_email=bool(shipment.get('send_packaged_email', False)),
        )

    # Shipping / carrier / delivery milestones require confirmed physical label & actual postage
    if shipment.get('postage_mode') not in ('production', 'manual'):
        raise NotificationBlocked('Valid production or manual postage evidence required')
    if shipment.get('print_state') != 'confirmed':
        raise NotificationBlocked('Physically confirmed usable label required')
    items = shipment.get('box_contents') or []
    if not items:
        raise NotificationBlocked('Explicit box contents required for shipment notification')
    url = tracking_url(shipment.get('carrier', ''), shipment.get('tracking_number', ''))

    if canonical == 'ready_for_pickup':
        pickup_date = (shipment.get('pickup_scheduled_date') or '').strip() or None
        pickup_confirmation = (shipment.get('pickup_confirmation') or '').strip() or None
        dropoff_planned = bool(shipment.get('dropoff_planned', False))
        if require_pickup_scheduled and not (pickup_date or dropoff_planned):
            raise NotificationBlocked('Scheduled carrier pickup or planned drop-off required before ready-for-shipment notification')
        event_at = _check_cutoff(
            shipment.get('pickup_recorded_at') or shipment.get('print_confirmed_at'),
            cutoff_iso,
            canonical,
        )
        return dict(
            shipment_id=str(shipment['shipment_id']),
            order_id=order_id,
            milestone=canonical,
            carrier=shipment['carrier'].strip().upper(),
            service=str(shipment.get('service') or '').strip(),
            tracking_number=shipment['tracking_number'].strip().upper(),
            tracking_url=url,
            recipient_email=recipient,
            partial_shipment=bool(shipment.get('partial_shipment', False)),
            box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
            pickup_scheduled_date=pickup_date,
            pickup_confirmation=pickup_confirmation,
            dropoff_planned=dropoff_planned,
            event_at=event_at,
        )

    if canonical == 'carrier_handover':
        event_at = _check_cutoff(shipment.get('handoff_at'), cutoff_iso, canonical)
        return dict(
            shipment_id=str(shipment['shipment_id']),
            order_id=order_id,
            milestone=canonical,
            carrier=shipment['carrier'].strip().upper(),
            service=str(shipment.get('service') or '').strip(),
            tracking_number=shipment['tracking_number'].strip().upper(),
            tracking_url=url,
            recipient_email=recipient,
            partial_shipment=bool(shipment.get('partial_shipment', False)),
            box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
            event_at=event_at,
        )

    # canonical == 'delivered'
    if not shipment.get('handoff_at'):
        raise NotificationBlocked('Actual carrier handover required before delivered milestone')
    if not (shipment.get('delivery_evidence') or '').strip():
        raise NotificationBlocked('Verified delivery evidence required; never infer delivery from elapsed time')
    event_at = _check_cutoff(shipment.get('delivered_at'), cutoff_iso, canonical)
    return dict(
        shipment_id=str(shipment['shipment_id']),
        order_id=order_id,
        milestone=canonical,
        carrier=shipment['carrier'].strip().upper(),
        service=str(shipment.get('service') or '').strip(),
        tracking_number=shipment['tracking_number'].strip().upper(),
        tracking_url=url,
        recipient_email=recipient,
        partial_shipment=bool(shipment.get('partial_shipment', False)),
        all_order_units_delivered=bool(shipment.get('all_order_units_delivered', False)),
        delivery_evidence=shipment['delivery_evidence'].strip(),
        box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
        event_at=event_at,
        send_email=bool(shipment.get('send_delivered_email', True)),
    )


def _render_html_body(subject: str, body: str, evidence: dict) -> str:
    paragraphs = []
    tracking_link = evidence.get('tracking_url')
    for block in body.strip().split('\n\n'):
        lines = []
        for line in block.split('\n'):
            if tracking_link and tracking_link in line:
                prefix, _, suffix = line.partition(tracking_link)
                esc_url = html.escape(tracking_link, quote=True)
                lines.append(
                    f'{html.escape(prefix)}<a href="{esc_url}">{esc_url}</a>{html.escape(suffix)}'
                )
            else:
                lines.append(html.escape(line))
        paragraphs.append('<p>' + '<br>\n'.join(lines) + '</p>')
    return (
        '<!doctype html><html><body style="font-family:sans-serif;line-height:1.5;color:#222;">'
        + f'<h3>{html.escape(subject)}</h3>'
        + ''.join(paragraphs)
        + '</body></html>'
    )


def render_notification(evidence: dict) -> dict:
    """Render deterministic transactional email payload without leaking internal IDs."""
    contents_lines = '\n'.join(f"- {item['quantity']}x {item['name']}" for item in evidence['box_contents'])
    scope = 'Part of your order' if evidence.get('partial_shipment') else 'Your order'
    milestone = evidence['milestone']
    tracking_part = evidence.get('tracking_number', '')

    if milestone == 'order_received':
        payment_note = (
            'Your order has been received with no payment required (zero balance).'
            if evidence.get('payment_mode') == 'zero_balance'
            else 'Your order and payment have been received.'
        )
        subject = f"Order #{evidence['order_id']} received"
        body = f"{payment_note}\n\nOrder #{evidence['order_id']} items:\n{contents_lines}\n"
        idem_key = f"order:{evidence['order_id']}:order_received"
    elif milestone == 'preparing':
        subject = f"We are preparing your order (#{evidence['order_id']})"
        body = (
            f"Good news — we have started physically preparing your order (#{evidence['order_id']}).\n\n"
            f"Items being prepared:\n{contents_lines}\n\n"
            f"We will send another update once your shipment is labeled and scheduled for carrier pickup.\n"
        )
        idem_key = f"order:{evidence['order_id']}:preparing"
    elif milestone == 'packaged':
        subject = f"Order #{evidence['order_id']} has been packaged"
        body = (
            f"{scope} (#{evidence['order_id']}) has been packaged and is awaiting shipping label confirmation.\n\n"
            f"Shipment reference: {evidence['shipment_id']}\n\n"
            f"Items in this package:\n{contents_lines}\n"
        )
        idem_key = f"{evidence['shipment_id']}:packaged"
    elif milestone == 'ready_for_pickup':
        pickup_date = evidence.get('pickup_scheduled_date')
        dropoff = evidence.get('dropoff_planned')
        pickup_line = (
            f"Scheduled {evidence['carrier']} pickup date: {pickup_date}\n"
            if pickup_date else (
                f"Dispatch method: Planned {evidence['carrier']} drop-off\n" if dropoff else ''
            )
        )
        subject = (
            f"Order #{evidence['order_id']} is ready for shipment (pickup scheduled {pickup_date})"
            if pickup_date else f"Order #{evidence['order_id']} is packed and ready for carrier pickup"
        )
        body = (
            f"{scope} (#{evidence['order_id']}) is packed with a confirmed shipping label and ready for "
            f"{evidence['carrier']} ({evidence['service']}) pickup or drop-off.\n\n"
            f"Shipment reference: {evidence['shipment_id']}\n"
            f"{pickup_line}"
            f"Tracking number: {evidence['tracking_number']}\n"
            f"Track package: {evidence['tracking_url']}\n"
            f"Note: {evidence['carrier']} has not yet taken custody of this package, and carrier tracking "
            f"may not update until {evidence['carrier']} scans the package into custody.\n\n"
            f"Items in this package:\n{contents_lines}\n"
        )
        idem_key = f"{evidence['shipment_id']}:ready_for_pickup:{tracking_part}"
    elif milestone == 'carrier_handover':
        subject = f"Order #{evidence['order_id']} has shipped via {evidence['carrier']}"
        body = (
            f"{scope} (#{evidence['order_id']}) has been confirmed in {evidence['carrier']} "
            f"({evidence['service']}) custody.\n\n"
            f"Shipment reference: {evidence['shipment_id']}\n"
            f"Tracking number: {evidence['tracking_number']}\n"
            f"Track package: {evidence['tracking_url']}\n\n"
            f"Items in this package:\n{contents_lines}\n"
        )
        idem_key = f"{evidence['shipment_id']}:carrier_handover:{tracking_part}"
    else:  # delivered
        subject = f"Order #{evidence['order_id']} has been delivered"
        body = (
            f"{scope} (#{evidence['order_id']}) has been delivered by {evidence['carrier']} "
            f"({evidence['service']}).\n\n"
            f"Shipment reference: {evidence['shipment_id']}\n"
            f"Tracking number: {evidence['tracking_number']}\n"
            f"Track package: {evidence['tracking_url']}\n\n"
            f"Items delivered:\n{contents_lines}\n"
        )
        idem_key = f"{evidence['shipment_id']}:delivered:{tracking_part}"

    digest = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
    html_body = _render_html_body(subject, body, evidence)
    return dict(
        to=evidence['recipient_email'],
        subject=subject,
        body=body,
        html_body=html_body,
        idempotency_key=idem_key,
        evidence_sha256=digest,
        milestone=milestone,
    )


def woo_fulfillment_status_payload(evidence: dict) -> dict:
    """Build custom WooCommerce fulfillment metadata without misusing Woo payment statuses."""
    milestone = evidence['milestone']
    status_map = {
        'order_received': 'received',
        'preparing': 'preparing',
        'packaged': 'packaged',
        'ready_for_pickup': 'ready_for_shipment',
        'carrier_handover': 'shipped',
        'delivered': 'delivered',
    }
    complete_woo_order = (
        milestone == 'delivered'
        and not evidence.get('partial_shipment', False)
        and bool(evidence.get('all_order_units_delivered', False))
    )
    meta = [
        {'key': '_rootedops_notifications_managed', 'value': 'yes'},
        {'key': '_rootedops_fulfillment_status', 'value': status_map[milestone]},
        {'key': '_rootedops_last_milestone', 'value': milestone},
        {'key': '_rootedops_last_milestone_at', 'value': evidence['event_at']},
    ]
    if evidence.get('tracking_number'):
        meta.append({
            'key': f"_rootedops_shipment_{evidence['shipment_id']}",
            'value': json.dumps({
                'shipment_id': evidence['shipment_id'],
                'milestone': milestone,
                'carrier': evidence.get('carrier'),
                'service': evidence.get('service'),
                'tracking_number': evidence.get('tracking_number'),
                'tracking_url': evidence.get('tracking_url'),
                'pickup_scheduled_date': evidence.get('pickup_scheduled_date'),
                'partial_shipment': bool(evidence.get('partial_shipment', False)),
            }, sort_keys=True),
        })
    payload = {'meta_data': meta}
    # Never alter Woo payment/processing status prematurely; only complete once all units are verified delivered.
    if complete_woo_order:
        payload['status'] = 'completed'
    return payload


def smtp_sender(host: str, port: int, *, from_addr: str, username: str = None,
                password: str = None, use_tls: bool = False, use_ssl: bool = False,
                reply_to: str = None, timeout: int = 15):
    """Return a transactional SMTP sender compatible with Mailpit or authenticated production SMTP."""
    def send(message: dict) -> str:
        msg = EmailMessage()
        msg['From'] = from_addr
        msg['To'] = message['to']
        if reply_to:
            msg['Reply-To'] = reply_to
        msg['Subject'] = message['subject']
        msg['Date'] = formatdate(localtime=False)
        msg['Message-ID'] = make_msgid(domain=from_addr.split('@')[-1].strip('> ') if '@' in from_addr else None)
        msg['X-RootedOps-Idempotency-Key'] = message['idempotency_key']
        msg.set_content(message['body'])
        if message.get('html_body'):
            msg.add_alternative(message['html_body'], subtype='html')
        smtp_cls = smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
        with smtp_cls(host, port, timeout=timeout) as client:
            if use_tls and not use_ssl:
                client.starttls()
            if username and password:
                client.login(username, password)
            client.send_message(msg)
        return f"smtp:{message['idempotency_key']}"
    return send


def init_ledger(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS shipment_notifications (
            idempotency_key TEXT PRIMARY KEY,
            shipment_id TEXT NOT NULL,
            order_id TEXT NOT NULL,
            milestone TEXT NOT NULL,
            tracking_number TEXT NOT NULL,
            evidence_sha256 TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('sending', 'sent', 'recorded', 'ambiguous', 'failed')),
            provider_message_id TEXT,
            updated_at TEXT NOT NULL
        )
    """)


def dispatch_notification(db: sqlite3.Connection, shipment: dict, milestone: str, *,
                          cutoff_iso: str, sender, enabled: bool = False,
                          woo_updater=None, require_pickup_scheduled: bool = False,
                          require_order_created_at: bool = False) -> dict:
    """Idempotently dispatch one milestone notification through *sender* (fail-closed when disabled)."""
    if not enabled:
        raise NotificationBlocked('Customer shipment notifications are disabled')
    evidence = validate_milestone_evidence(
        shipment, milestone, cutoff_iso=cutoff_iso,
        require_pickup_scheduled=require_pickup_scheduled,
        require_order_created_at=require_order_created_at,
    )
    message = render_notification(evidence)
    key = message['idempotency_key']
    now = datetime.now(timezone.utc).isoformat()
    init_ledger(db)
    existing = db.execute(
        'SELECT state, provider_message_id FROM shipment_notifications WHERE idempotency_key=?', (key,)
    ).fetchone()
    if existing:
        state, msg_id = existing
        if state in ('sent', 'recorded'):
            return dict(status='duplicate', idempotency_key=key, provider_message_id=msg_id)
        if state in ('sending', 'ambiguous'):
            # Ambiguous delivery must be reviewed before resending to avoid customer duplicates.
            return dict(status='ambiguous_review_required', idempotency_key=key, provider_message_id=msg_id)

    skip_email = (
        (evidence['milestone'] == 'order_received' and evidence.get('woo_native_receipt_handled', True))
        or (evidence['milestone'] == 'packaged' and not evidence.get('send_email', False))
        or (evidence['milestone'] == 'delivered' and not evidence.get('send_email', True))
    )

    with db:
        db.execute(
            """INSERT INTO shipment_notifications
               (idempotency_key, shipment_id, order_id, milestone, tracking_number, evidence_sha256, state, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, 'sending', ?)
               ON CONFLICT(idempotency_key) DO UPDATE SET state='sending', updated_at=excluded.updated_at""",
            (key, evidence['shipment_id'], evidence['order_id'], evidence['milestone'],
             evidence.get('tracking_number', ''), message['evidence_sha256'], now),
        )
    woo_payload = woo_fulfillment_status_payload(evidence)
    # Isolate SMTP delivery from WooCommerce metadata updates: record durable sent/recorded state
    # before invoking woo_updater so a Woo API timeout can never trigger a duplicate customer email
    # or misclassify an unsent email as ambiguous.
    try:
        provider_id = 'status_only' if skip_email else sender(message)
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
    final_state = 'recorded' if skip_email else 'sent'
    with db:
        db.execute(
            "UPDATE shipment_notifications SET state=?, provider_message_id=?, updated_at=? WHERE idempotency_key=?",
            (final_state, str(provider_id), datetime.now(timezone.utc).isoformat(), key),
        )
    woo_error = None
    if woo_updater is not None:
        try:
            woo_updater(evidence['order_id'], woo_payload)
        except Exception as exc:
            woo_error = type(exc).__name__
    result = dict(status=final_state, idempotency_key=key, provider_message_id=str(provider_id), woo_payload=woo_payload)
    if woo_error:
        result['woo_sync_error'] = woo_error
    return result


def sync_order_notifications(db: sqlite3.Connection, order_snapshot: dict, *,
                             cutoff_iso: str, sender, enabled: bool = False,
                             woo_updater=None, require_pickup_scheduled: bool = True,
                             require_order_created_at: bool = True,
                             send_delivered_email: bool = False) -> list:
    """Evaluate all eligible milestones for one order and its boxes in lifecycle order."""
    if not enabled:
        raise NotificationBlocked('Customer shipment notifications are disabled')
    # Enforce order creation cutoff up front so historical orders never emit new emails
    # merely because handover or delivery is recorded after the cutoff.
    _check_order_cutoff(order_snapshot, cutoff_iso, required=require_order_created_at)
    results = []
    if order_snapshot.get('order_created_at') and order_snapshot.get('payment_mode') in ('paid', 'zero_balance'):
        if order_snapshot.get('order_items') or order_snapshot.get('assigned_contents'):
            results.append(dispatch_notification(
                db, order_snapshot, 'order_received',
                cutoff_iso=cutoff_iso, sender=sender, enabled=True, woo_updater=woo_updater,
                require_order_created_at=require_order_created_at,
            ))
    if order_snapshot.get('first_assigned_unit_code') and order_snapshot.get('first_assigned_at'):
        results.append(dispatch_notification(
            db, order_snapshot, 'preparing',
            cutoff_iso=cutoff_iso, sender=sender, enabled=True, woo_updater=woo_updater,
            require_order_created_at=require_order_created_at,
        ))
    for box in order_snapshot.get('boxes', []):
        merged = {
            'order_id': order_snapshot['order_id'],
            'order_created_at': order_snapshot.get('order_created_at'),
            'billing_email': order_snapshot.get('billing_email'),
            'cancelled': order_snapshot.get('cancelled') or box.get('cancelled'),
            'refunded': order_snapshot.get('refunded') or box.get('refunded'),
            'send_delivered_email': send_delivered_email,
            **box,
        }
        if merged.get('preparation') == 'ready' and merged.get('packaged_at'):
            results.append(dispatch_notification(
                db, merged, 'packaged',
                cutoff_iso=cutoff_iso, sender=sender, enabled=True, woo_updater=woo_updater,
                require_order_created_at=require_order_created_at,
            ))
        if (merged.get('postage_mode') in ('production', 'manual')
                and merged.get('print_state') == 'confirmed'
                and (not require_pickup_scheduled or merged.get('pickup_scheduled_date') or merged.get('dropoff_planned'))):
            results.append(dispatch_notification(
                db, merged, 'ready_for_pickup',
                cutoff_iso=cutoff_iso, sender=sender, enabled=True,
                woo_updater=woo_updater, require_pickup_scheduled=require_pickup_scheduled,
                require_order_created_at=require_order_created_at,
            ))
        if merged.get('handoff_at'):
            results.append(dispatch_notification(
                db, merged, 'carrier_handover',
                cutoff_iso=cutoff_iso, sender=sender, enabled=True, woo_updater=woo_updater,
                require_order_created_at=require_order_created_at,
            ))
        if merged.get('delivered_at') and merged.get('delivery_evidence'):
            results.append(dispatch_notification(
                db, merged, 'delivered',
                cutoff_iso=cutoff_iso, sender=sender, enabled=True, woo_updater=woo_updater,
                require_order_created_at=require_order_created_at,
            ))
    return results


def _woo_rest_request(origin: str, authorization: str, method: str, path: str, payload: dict = None) -> dict:
    import subprocess
    if origin not in ('https://shop-test.danks.store', 'https://danks.store', 'https://dankmushrooms.net'):
        raise ValueError('Exact reviewed WooCommerce origin required')
    if any(ord(c) < 32 for c in authorization):
        raise ValueError('Invalid Woo authorization header')
    argv = ['curl', '--disable', '--config', '-', '--silent', '--max-time', '30',
            '--proto', '=https', '--header', 'Content-Type: application/json', '-X', method]
    if payload is not None:
        argv += ['--data-binary', json.dumps(payload)]
    argv += ['--write-out', '\n%{http_code}', origin + '/wp-json/wc/v3' + path]
    result = subprocess.run(argv, input='header = ' + json.dumps('Authorization: ' + authorization) + '\n',
                            text=True, capture_output=True)
    body, _, code = result.stdout.rpartition('\n')
    if result.returncode or code not in ('200', '201'):
        raise RuntimeError(f'WooCommerce REST request failed (HTTP {code or "net"})')
    return json.loads(body)


def _main():
    import argparse
    import os
    from pathlib import Path
    from private_config import read_private_json

    parser = argparse.ArgumentParser(description='Customer fulfillment and shipment notification runner.')
    parser.add_argument('command', choices=('sync', 'verify-config'))
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--ledger', type=Path)
    args = parser.parse_args()
    cfg = read_private_json(args.config, expected_credential_names={'commerce-notifications.json'})
    if args.command == 'verify-config':
        print(json.dumps({
            'ok': True,
            'enabled': bool(cfg.get('enabled')),
            'cutoff_iso': cfg.get('cutoff_iso'),
            'site_key': cfg.get('site_key'),
            'require_pickup_scheduled': bool(cfg.get('require_pickup_scheduled', True)),
        }))
        return
    if cfg.get('enabled') is not True:
        print(json.dumps({'ok': True, 'enabled': False, 'dispatched': []}))
        return
    if not args.ledger:
        parser.error('--ledger is required for sync')
    host = os.environ['COMMERCE_NOTIFICATIONS_SMTP_HOST']
    port = int(os.environ['COMMERCE_NOTIFICATIONS_SMTP_PORT'])
    sender = smtp_sender(
        host, port,
        from_addr=os.environ['COMMERCE_NOTIFICATIONS_FROM'],
        username=os.environ.get('COMMERCE_NOTIFICATIONS_SMTP_USER') or None,
        password=os.environ.get('COMMERCE_NOTIFICATIONS_SMTP_PASSWORD') or None,
        use_tls=os.environ.get('COMMERCE_NOTIFICATIONS_SMTP_TLS', 'false').lower() == 'true',
        use_ssl=os.environ.get('COMMERCE_NOTIFICATIONS_SMTP_SSL', 'false').lower() == 'true',
        reply_to=os.environ.get('COMMERCE_NOTIFICATIONS_REPLY_TO') or None,
    )
    woo_origin = cfg.get('woo_origin')
    woo_auth = os.environ.get('WOO_AUTHORIZATION') or None
    woo_updater = (
        (lambda oid, payload: _woo_rest_request(woo_origin, woo_auth, 'PUT', f'/orders/{quote(str(oid), safe="")}', payload))
        if cfg.get('woo_sync_enabled') and woo_origin and woo_auth else None
    )
    import psycopg
    conn = sqlite3.connect(str(args.ledger))
    try:
        init_ledger(conn)
        dispatched = []
        with psycopg.connect(os.environ['COMMERCE_LIVE_MP_DSN']) as pg:
            site = cfg.get('site_key', 'danks.store')
            orders = pg.execute(
                """SELECT o.external_order_id, o.status, o.snapshot, o.created_at,
                          min(a.created_at) AS first_assigned_at,
                          min(a.product_code) AS first_unit_code,
                          count(a.reference) AS total_assigned_units
                   FROM public.mp_commerce_orders o
                   LEFT JOIN public.mp_commerce_inventory_assignments a
                     ON (a.provider, a.site_key, a.external_order_id) = (o.provider, o.site_key, o.external_order_id)
                   WHERE o.provider = 'woocommerce' AND o.site_key = %s
                     AND o.reservation_confirmed
                   GROUP BY o.external_order_id, o.status, o.snapshot, o.created_at
                   ORDER BY o.external_order_id::bigint DESC LIMIT 100""",
                (site,),
            ).fetchall()
            for order_id, status, snapshot, order_created_at, first_assigned_at, first_unit_code, total_assigned_units in orders:
                order_created_iso = (
                    snapshot.get('source_created_gmt')
                    or (order_created_at.isoformat() if order_created_at else None)
                )
                try:
                    _check_order_cutoff({'order_created_at': order_created_iso}, cfg['cutoff_iso'], required=True)
                except NotificationBlocked:
                    continue
                billing_email = (snapshot.get('billing_email')
                                 or (cfg.get('billing_email_overrides') or {}).get(order_id) or '')
                woo_line_names = {}
                if (not billing_email) and woo_origin and woo_auth:
                    try:
                        woo_order = _woo_rest_request(woo_origin, woo_auth, 'GET', f'/orders/{quote(str(order_id), safe="")}')
                        billing_email = ((woo_order.get('billing') or {}).get('email') or '').strip()
                        for li in woo_order.get('line_items') or []:
                            woo_line_names[str(li.get('id'))] = str(li.get('name') or 'Item')
                    except Exception:
                        continue
                if not billing_email:
                    continue

                total_ordered_units = sum(int(l.get('quantity', 1)) for l in (snapshot.get('lines') or []))
                box_rows = pg.execute(
                    """SELECT b.id::text, b.reference, b.preparation, b.postage, b.carrier_environment,
                              b.carrier, b.service, b.tracking, b.print_state, b.handover_at, b.delivered_at,
                              b.delivery_note, b.pickup_note, b.created_at,
                              (SELECT pk.confirmed_date::text FROM public.mp_carrier_pickup_boxes pb
                               JOIN public.mp_carrier_pickups pk ON pk.id = pb.pickup_id
                               WHERE pb.box_id = b.id AND pb.active AND pk.status = 'scheduled' LIMIT 1),
                              (SELECT pk.confirmation FROM public.mp_carrier_pickup_boxes pb
                               JOIN public.mp_carrier_pickups pk ON pk.id = pb.pickup_id
                               WHERE pb.box_id = b.id AND pb.active AND pk.status = 'scheduled' LIMIT 1),
                              (SELECT max(au.created_at) FROM public.mp_shipping_audit au
                               WHERE au.box_id = b.id AND au.action = 'prepare'),
                              (SELECT max(au.created_at) FROM public.mp_shipping_audit au
                               WHERE au.box_id = b.id AND au.action = 'confirm_print'),
                              (SELECT max(au.created_at) FROM public.mp_shipping_audit au
                               WHERE au.box_id = b.id AND au.action = 'note'),
                              (SELECT count(*) FROM public.mp_shipping_box_units u WHERE u.box_id = b.id)
                       FROM public.mp_shipping_boxes b
                       WHERE b.provider = 'woocommerce' AND b.site_key = %s AND b.external_order_id = %s""",
                    (site, order_id),
                ).fetchall()

                delivered_units = sum(int(r[19] or 0) for r in box_rows if r[10] is not None)
                all_delivered = total_ordered_units > 0 and delivered_units >= total_ordered_units
                boxes = []
                for row in box_rows:
                    (bid, ref, prep, postage, cenv, carrier, service, tracking, pstate,
                     handover_at, delivered_at, dnote, pnote, created_at, pk_date, pk_conf,
                     prep_at, confirm_at, note_at, unit_count) = row
                    unit_rows = pg.execute(
                        """SELECT coalesce(nullif(public.mp_shipping_unit_display(a)->>'item_name', ''), a.product_code, 'Item') AS nm,
                                  count(*)::int AS qty
                           FROM public.mp_shipping_box_units u
                           JOIN public.mp_commerce_inventory_assignments a
                             ON (a.provider, a.site_key, a.reference) = (u.provider, u.site_key, u.assignment_reference)
                           WHERE u.box_id = %s::uuid
                           GROUP BY 1 ORDER BY 1""",
                        (bid,),
                    ).fetchall()
                    box_items = [dict(name=nm, quantity=qty) for nm, qty in unit_rows] or [
                        dict(name=l.get('name') or woo_line_names.get(str(l.get('line_id'))) or l.get('erp_item_code') or 'Item',
                             quantity=int(l.get('quantity', 1)))
                        for l in snapshot.get('lines', [])
                    ]
                    manual_date = re.match(r'^(\d{4}-\d{2}-\d{2}) · ', pnote or '')
                    dropoff_planned = bool(pnote and re.search(r'drop[- ]?off|post office', pnote, re.IGNORECASE))
                    scheduled_date = pk_date or (manual_date.group(1) if manual_date else None)
                    partial = total_ordered_units > 0 and int(unit_count or 0) > 0 and int(unit_count) < total_ordered_units
                    boxes.append(dict(
                        shipment_id=ref,
                        preparation=prep,
                        packaged_at=(prep_at or created_at).isoformat() if (prep_at or created_at) else None,
                        postage_mode='production' if cenv == 'production' else ('manual' if cenv == 'manual_actual' else None),
                        carrier=carrier or 'USPS',
                        service=service or '',
                        tracking_number=tracking or '',
                        print_state=pstate,
                        print_confirmed_at=(confirm_at or created_at).isoformat() if (confirm_at or created_at) else None,
                        pickup_scheduled_date=scheduled_date,
                        pickup_confirmation=pk_conf or (pnote if manual_date else None),
                        dropoff_planned=dropoff_planned,
                        pickup_recorded_at=(note_at or confirm_at or created_at).isoformat() if (note_at or confirm_at or created_at) else None,
                        handoff_at=handover_at.isoformat() if handover_at else None,
                        delivered_at=delivered_at.isoformat() if delivered_at else None,
                        delivery_evidence=dnote,
                        partial_shipment=partial,
                        all_order_units_delivered=all_delivered,
                        box_contents=box_items,
                    ))
                order_items = [
                    dict(name=l.get('name') or woo_line_names.get(str(l.get('line_id'))) or l.get('erp_item_code') or 'Item',
                         quantity=int(l.get('quantity', 1)))
                    for l in snapshot.get('lines', [])
                ]
                snap = dict(
                    order_id=order_id,
                    order_created_at=order_created_iso,
                    payment_mode='zero_balance' if str(snapshot.get('total', '')) in ('0', '0.00') else 'paid',
                    order_items=order_items,
                    billing_email=billing_email,
                    cancelled=status == 'cancelled',
                    refunded=bool(snapshot.get('refunds')),
                    first_assigned_unit_code=first_unit_code,
                    first_assigned_at=first_assigned_at.isoformat() if first_assigned_at else None,
                    assigned_contents=order_items,
                    boxes=boxes,
                )
                try:
                    dispatched.extend(sync_order_notifications(
                        conn, snap, cutoff_iso=cfg['cutoff_iso'], sender=sender, enabled=True,
                        woo_updater=woo_updater,
                        require_pickup_scheduled=bool(cfg.get('require_pickup_scheduled', True)),
                        require_order_created_at=True,
                        send_delivered_email=bool(cfg.get('send_delivered_email', False)),
                    ))
                except NotificationBlocked:
                    continue
        print(json.dumps({'ok': True, 'enabled': True, 'dispatched': dispatched}, default=str))
    finally:
        conn.close()


if __name__ == '__main__':
    _main()
