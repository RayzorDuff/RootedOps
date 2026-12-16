"""Customer order and shipment fulfillment event synchronization (#255 / #258 / Release B).

Architecture:
- MushroomProcess is authoritative for physical fulfillment events and per-box contents.
- RootedOps validates milestone evidence, enforces historical order/event cutoffs, tracks
  durable idempotency/reconciliation state, and delivers authenticated server-side events
  to WooCommerce (`/wp-json/rootedops/v1/orders/{id}/fulfillment-events`).
- WooCommerce (`wordpress/dank-mu-plugins/rootedops-fulfillment.php`) owns customer-facing
  commerce emails (`WC_Email_RootedOps_*` + native WooCommerce order emails), customer
  identity, templates, branding, and the site's configured WordPress mailer.

Six strictly distinct milestones:
- `order_received`: records intake metadata without duplicating native WooCommerce order
  confirmation emails.
- `preparing`: triggered ONLY when the first physical inventory unit is assigned in
  MushroomProcess (`first_assigned_at`). Never triggered merely by reservation or payment.
- `packaged`: records box preparation metadata without duplicating ready-for-shipment email.
- `ready_for_pickup` (alias `ready_for_shipment`): packed box with valid production or
  manual postage, physically confirmed usable label (`print_state == 'confirmed'`), and
  (when required) scheduled carrier pickup or planned drop-off.
- `carrier_handover` (alias `shipped`): actual confirmed carrier custody (`handoff_at`).
  Never triggered merely by label purchase, print, or scheduled pickup.
- `delivered`: verified delivery evidence (`delivered_at` + evidence); email is opt-in
  (`send_delivered_email`, default false) and honors WooCommerce email settings.
"""
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
import subprocess
from urllib.parse import quote

MILESTONES = (
    'order_received',
    'preparing',
    'packaged',
    'ready_for_pickup',
    'carrier_handover',
    'delivered',
    'ready_for_customer_pickup',
    'customer_collected',
    'local_delivery_started',
    'local_delivery_completed',
)
FULFILLMENT_METHODS = ('shipping', 'local_delivery', 'pickup')
CARRIER_MILESTONES = ('ready_for_pickup', 'carrier_handover', 'delivered')
LOCAL_DELIVERY_MILESTONES = ('local_delivery_started', 'local_delivery_completed')
CUSTOMER_PICKUP_MILESTONES = ('ready_for_customer_pickup', 'customer_collected')
MILESTONE_ALIASES = {
    'ready_for_shipment': 'ready_for_pickup',
    'shipped': 'carrier_handover',
}
TRACKING_PATTERNS = {
    'USPS': (re.compile(r'^[A-Z0-9]{10,34}$'), 'https://tools.usps.com/go/TrackConfirmAction?tLabels={tracking}'),
    'UPS': (re.compile(r'^1Z[A-Z0-9]{16}$'), 'https://www.ups.com/track?tracknum={tracking}'),
    'FEDEX': (re.compile(r'^[0-9]{12,22}$'), 'https://www.fedex.com/fedextrack/?trknbr={tracking}'),
}
ALLOWED_WOO_ORIGINS = (
    'https://shop-test.danks.store',
    'https://danks.store',
    'https://dankmushrooms.net',
)
LOOPBACK_HTTP_RE = re.compile(r'^http://(127\.0\.0\.1|localhost)(:[0-9]{1,5})?$')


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
    """Validate persisted physical evidence before constructing a WooCommerce fulfillment event."""
    canonical = normalize_milestone(milestone)
    if canonical not in MILESTONES:
        raise NotificationBlocked(f'Unsupported milestone: {milestone}')
    if shipment.get('cancelled') or shipment.get('refunded'):
        raise NotificationBlocked('Cancelled or refunded shipment cannot notify')
    _check_order_cutoff(shipment, cutoff_iso, required=require_order_created_at or canonical == 'order_received')
    method = str(shipment.get('fulfillment_method') or shipment.get('method') or 'shipping').strip().lower()
    if method not in FULFILLMENT_METHODS:
        raise NotificationBlocked(f'Unsupported fulfillment method: {method}')
    order_id = str(shipment['order_id'])
    order_created_at = (shipment.get('order_created_at') or shipment.get('source_created_gmt') or '').strip() or None

    if canonical == 'order_received':
        event_at = _check_cutoff(order_created_at, cutoff_iso, canonical)
        payment_mode = shipment.get('payment_mode')
        if payment_mode not in ('paid', 'zero_balance'):
            raise NotificationBlocked('Verified payment or zero-balance confirmation required')
        items = shipment.get('order_items') or shipment.get('box_contents') or []
        if not items:
            raise NotificationBlocked('Order items required for order receipt event')
        return dict(
            shipment_id=f'ORDER-{order_id}',
            order_id=order_id,
            order_created_at=order_created_at,
            fulfillment_method=method,
            milestone=canonical,
            payment_mode=payment_mode,
            box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
            event_at=event_at,
            send_email=False,  # Native WooCommerce order emails handle receipt.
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
            order_created_at=order_created_at,
            fulfillment_method=method,
            milestone=canonical,
            partial_shipment=bool(shipment.get('partial_shipment', False)),
            box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
            event_at=event_at,
            send_email=True,
        )

    if canonical == 'packaged':
        if shipment.get('preparation') != 'ready':
            raise NotificationBlocked('Completed box preparation required before packaged status')
        event_at = _check_cutoff(shipment.get('packaged_at'), cutoff_iso, canonical)
        items = shipment.get('box_contents') or []
        if not items:
            raise NotificationBlocked('Explicit box contents required for packaged event')
        return dict(
            shipment_id=str(shipment['shipment_id']),
            order_id=order_id,
            order_created_at=order_created_at,
            fulfillment_method=method,
            milestone=canonical,
            partial_shipment=bool(shipment.get('partial_shipment', False)),
            box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
            event_at=event_at,
            send_email=bool(shipment.get('send_packaged_email', False)),
        )

    if canonical in CUSTOMER_PICKUP_MILESTONES:
        if method != 'pickup':
            raise NotificationBlocked('Customer pickup milestone is only valid for customer pickup orders')
        items = shipment.get('box_contents') or []
        if not items:
            raise NotificationBlocked('Explicit package contents required for customer pickup notification')
        if canonical == 'ready_for_customer_pickup':
            if shipment.get('preparation') != 'ready':
                raise NotificationBlocked('Prepared pickup package required before ready-for-customer-pickup notification')
            event_at = _check_cutoff(shipment.get('packaged_at'), cutoff_iso, canonical)
            return dict(
                shipment_id=str(shipment['shipment_id']),
                order_id=order_id,
                order_created_at=order_created_at,
                fulfillment_method='pickup',
                milestone=canonical,
                partial_shipment=bool(shipment.get('partial_shipment', False)),
                box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
                event_at=event_at,
                send_email=True,
            )
        # canonical == 'customer_collected'
        collected_ts = shipment.get('delivered_at') or shipment.get('handoff_at')
        event_at = _check_cutoff(collected_ts, cutoff_iso, canonical)
        if not (shipment.get('delivery_evidence') or '').strip():
            raise NotificationBlocked('Customer collection evidence required')
        return dict(
            shipment_id=str(shipment['shipment_id']),
            order_id=order_id,
            order_created_at=order_created_at,
            fulfillment_method='pickup',
            milestone=canonical,
            partial_shipment=bool(shipment.get('partial_shipment', False)),
            all_order_units_delivered=bool(shipment.get('all_order_units_delivered', False)),
            delivery_evidence=shipment['delivery_evidence'].strip(),
            box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
            event_at=event_at,
            send_email=bool(shipment.get('send_collected_email', False)),
        )

    if canonical in LOCAL_DELIVERY_MILESTONES:
        if method != 'local_delivery':
            raise NotificationBlocked('Local delivery milestone is only valid for local delivery orders')
        items = shipment.get('box_contents') or []
        if not items:
            raise NotificationBlocked('Explicit package contents required for local delivery notification')
        if canonical == 'local_delivery_started':
            event_at = _check_cutoff(shipment.get('handoff_at'), cutoff_iso, canonical)
            return dict(
                shipment_id=str(shipment['shipment_id']),
                order_id=order_id,
                order_created_at=order_created_at,
                fulfillment_method='local_delivery',
                milestone=canonical,
                partial_shipment=bool(shipment.get('partial_shipment', False)),
                box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
                event_at=event_at,
                send_email=True,
            )
        # canonical == 'local_delivery_completed'
        if not shipment.get('handoff_at'):
            raise NotificationBlocked('Local delivery departure required before local delivery completion')
        if not (shipment.get('delivery_evidence') or '').strip():
            raise NotificationBlocked('Recipient or authorized drop-location evidence required for local delivery completion')
        event_at = _check_cutoff(shipment.get('delivered_at'), cutoff_iso, canonical)
        return dict(
            shipment_id=str(shipment['shipment_id']),
            order_id=order_id,
            order_created_at=order_created_at,
            fulfillment_method='local_delivery',
            milestone=canonical,
            partial_shipment=bool(shipment.get('partial_shipment', False)),
            all_order_units_delivered=bool(shipment.get('all_order_units_delivered', False)),
            delivery_evidence=shipment['delivery_evidence'].strip(),
            box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
            event_at=event_at,
            send_email=bool(shipment.get('send_delivered_email', False)),
        )

    # Commercial carrier shipping milestones strictly require method == 'shipping',
    # confirmed physical label, and actual postage.
    if method != 'shipping':
        raise NotificationBlocked('Carrier shipping milestone is only valid for commercial shipping orders')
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
            order_created_at=order_created_at,
            fulfillment_method='shipping',
            milestone=canonical,
            carrier=shipment['carrier'].strip().upper(),
            service=str(shipment.get('service') or '').strip(),
            tracking_number=shipment['tracking_number'].strip().upper(),
            tracking_url=url,
            partial_shipment=bool(shipment.get('partial_shipment', False)),
            box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
            pickup_scheduled_date=pickup_date,
            pickup_confirmation=pickup_confirmation,
            dropoff_planned=dropoff_planned,
            event_at=event_at,
            send_email=True,
        )

    if canonical == 'carrier_handover':
        event_at = _check_cutoff(shipment.get('handoff_at'), cutoff_iso, canonical)
        return dict(
            shipment_id=str(shipment['shipment_id']),
            order_id=order_id,
            order_created_at=order_created_at,
            fulfillment_method='shipping',
            milestone=canonical,
            carrier=shipment['carrier'].strip().upper(),
            service=str(shipment.get('service') or '').strip(),
            tracking_number=shipment['tracking_number'].strip().upper(),
            tracking_url=url,
            partial_shipment=bool(shipment.get('partial_shipment', False)),
            box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
            event_at=event_at,
            send_email=True,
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
        order_created_at=order_created_at,
        fulfillment_method='shipping',
        milestone=canonical,
        carrier=shipment['carrier'].strip().upper(),
        service=str(shipment.get('service') or '').strip(),
        tracking_number=shipment['tracking_number'].strip().upper(),
        tracking_url=url,
        partial_shipment=bool(shipment.get('partial_shipment', False)),
        all_order_units_delivered=bool(shipment.get('all_order_units_delivered', False)),
        delivery_evidence=shipment['delivery_evidence'].strip(),
        box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
        event_at=event_at,
        send_email=bool(shipment.get('send_delivered_email', False)),
    )


def event_idempotency_key(evidence: dict) -> str:
    milestone = evidence['milestone']
    if milestone in ('order_received', 'preparing'):
        return f"order:{evidence['order_id']}:{milestone}"
    if milestone in ('packaged',) + CUSTOMER_PICKUP_MILESTONES + LOCAL_DELIVERY_MILESTONES:
        return f"{evidence['shipment_id']}:{milestone}"
    return f"{evidence['shipment_id']}:{milestone}:{evidence.get('tracking_number', '')}"


def build_fulfillment_event(evidence: dict, *, cutoff_iso: str) -> dict:
    """Build a deterministic, PII-free fulfillment event payload for WooCommerce."""
    key = event_idempotency_key(evidence)
    digest = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
    payload = dict(
        event_key=key,
        idempotency_key=key,
        order_id=evidence['order_id'],
        shipment_id=evidence['shipment_id'],
        fulfillment_method=evidence.get('fulfillment_method', 'shipping'),
        milestone=evidence['milestone'],
        event_at=evidence['event_at'],
        cutoff_iso=cutoff_iso,
        partial_shipment=bool(evidence.get('partial_shipment', False)),
        all_order_units_delivered=bool(evidence.get('all_order_units_delivered', False)),
        box_contents=evidence['box_contents'],
        send_email=bool(evidence.get('send_email', False)),
        evidence_sha256=digest,
    )
    if evidence.get('order_created_at'):
        payload['order_created_at'] = evidence['order_created_at']
    if evidence.get('carrier'):
        payload['carrier'] = evidence['carrier']
    if evidence.get('service'):
        payload['service'] = evidence['service']
    if evidence.get('tracking_number'):
        payload['tracking_number'] = evidence['tracking_number']
    if evidence.get('tracking_url'):
        payload['tracking_url'] = evidence['tracking_url']
    if evidence.get('pickup_scheduled_date'):
        payload['pickup_scheduled_date'] = evidence['pickup_scheduled_date']
    if evidence.get('dropoff_planned'):
        payload['dropoff_planned'] = True
    return payload


def _validate_woo_origin(origin: str, *, allow_http_loopback: bool = False) -> str:
    cleaned = (origin or '').strip().rstrip('/')
    if cleaned in ALLOWED_WOO_ORIGINS:
        return cleaned
    if allow_http_loopback and LOOPBACK_HTTP_RE.fullmatch(cleaned):
        return cleaned
    raise ValueError('Exact reviewed WooCommerce origin required')


def _woo_rootedops_request(origin: str, authorization: str, method: str, path: str,
                           payload: dict = None, *, allow_http_loopback: bool = False,
                           timeout: int = 30) -> dict:
    base = _validate_woo_origin(origin, allow_http_loopback=allow_http_loopback)
    if not authorization or any(ord(c) < 32 for c in authorization):
        raise ValueError('Invalid WooCommerce authorization header')
    proto = '=http' if base.startswith('http://') else '=https'
    argv = [
        'curl', '--disable', '--config', '-', '--silent', '--max-time', str(int(timeout)),
        '--proto', proto, '--header', 'Content-Type: application/json', '-X', method,
    ]
    if payload is not None:
        argv += ['--data-binary', json.dumps(payload, sort_keys=True)]
    argv += ['--write-out', '\n%{http_code}', base + '/wp-json/rootedops/v1' + path]
    result = subprocess.run(
        argv,
        input='header = ' + json.dumps('Authorization: ' + authorization) + '\n',
        text=True,
        capture_output=True,
    )
    if result.returncode == 28:
        raise TimeoutError(f'WooCommerce fulfillment event request timed out ({method} {path})')
    body, _, code = result.stdout.rpartition('\n')
    if result.returncode:
        raise RuntimeError(f'WooCommerce fulfillment event transport error (curl {result.returncode})')
    parsed = None
    try:
        parsed = json.loads(body) if body.strip() else {}
    except json.JSONDecodeError:
        parsed = {}
    if code == '409':
        msg = str(parsed.get('message') or 'WooCommerce rejected fulfillment event')
        if any(tok in msg for tok in ('Historical', 'Cancelled', 'refunded')):
            raise NotificationBlocked(msg)
        raise RuntimeError(f'WooCommerce fulfillment event conflict (HTTP 409): {msg}')
    if code not in ('200', '201'):
        msg = str(parsed.get('message') or f'HTTP {code or "net"}')
        raise RuntimeError(f'WooCommerce fulfillment event failed (HTTP {code or "net"}): {msg}')
    return parsed


def woo_event_transport(origin: str, authorization: str, *, allow_http_loopback: bool = False,
                        timeout: int = 30):
    """Return `(deliver, reconcile)` callables targeting `rootedops-fulfillment.php` REST endpoints."""
    base = _validate_woo_origin(origin, allow_http_loopback=allow_http_loopback)

    def deliver(order_id: str, event: dict) -> dict:
        return _woo_rootedops_request(
            base, authorization, 'POST',
            f'/orders/{quote(str(order_id), safe="")}/fulfillment-events',
            event, allow_http_loopback=allow_http_loopback, timeout=timeout,
        )

    def reconcile(order_id: str, event_key: str) -> dict:
        data = _woo_rootedops_request(
            base, authorization, 'GET',
            f'/orders/{quote(str(order_id), safe="")}/fulfillment-events',
            allow_http_loopback=allow_http_loopback, timeout=timeout,
        )
        events = data.get('events') or {}
        if event_key in events:
            entry = events[event_key]
            return dict(found=True, status=entry.get('status') or 'recorded', email_id=entry.get('email_id'))
        return dict(found=False)

    return deliver, reconcile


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
                          cutoff_iso: str, deliver, reconcile=None, enabled: bool = False,
                          require_pickup_scheduled: bool = False,
                          require_order_created_at: bool = False) -> dict:
    """Idempotently deliver one validated fulfillment event to WooCommerce (fail-closed when disabled)."""
    if not enabled:
        raise NotificationBlocked('Customer shipment notifications are disabled')
    evidence = validate_milestone_evidence(
        shipment, milestone, cutoff_iso=cutoff_iso,
        require_pickup_scheduled=require_pickup_scheduled,
        require_order_created_at=require_order_created_at,
    )
    event = build_fulfillment_event(evidence, cutoff_iso=cutoff_iso)
    key = event['event_key']
    now = datetime.now(timezone.utc).isoformat()
    init_ledger(db)
    existing = db.execute(
        'SELECT state, provider_message_id FROM shipment_notifications WHERE idempotency_key=?', (key,)
    ).fetchone()
    if existing:
        state, msg_id = existing
        if state in ('sent', 'recorded'):
            return dict(status='duplicate', idempotency_key=key, event_key=key, provider_message_id=msg_id)
        if state in ('sending', 'ambiguous'):
            if reconcile is None:
                return dict(status='ambiguous_review_required', idempotency_key=key, event_key=key,
                            provider_message_id=msg_id)
            try:
                checked = reconcile(evidence['order_id'], key)
            except Exception:
                return dict(status='ambiguous_review_required', idempotency_key=key, event_key=key,
                            provider_message_id=msg_id)
            if checked.get('found'):
                remote_status = checked.get('status')
                if remote_status == 'sending':
                    with db:
                        db.execute(
                            "UPDATE shipment_notifications SET state='ambiguous', updated_at=? WHERE idempotency_key=?",
                            (datetime.now(timezone.utc).isoformat(), key),
                        )
                    return dict(
                        status='ambiguous_review_required',
                        prior_status='sending',
                        idempotency_key=key,
                        event_key=key,
                        provider_message_id=msg_id,
                        email_sent=False,
                    )
                if remote_status != 'failed':
                    prior_state = remote_status if remote_status in ('sent', 'recorded') else 'recorded'
                    receipt_id = f"woo:{checked.get('email_id') or 'event'}:{key}"
                    with db:
                        db.execute(
                            "UPDATE shipment_notifications SET state=?, provider_message_id=?, updated_at=? WHERE idempotency_key=?",
                            (prior_state, receipt_id, datetime.now(timezone.utc).isoformat(), key),
                        )
                    return dict(
                        status='reconciled_delivered',
                        prior_status=prior_state,
                        idempotency_key=key,
                        event_key=key,
                        provider_message_id=receipt_id,
                        email_sent=False,
                    )
            # WooCommerce confirmed the request either never arrived or failed before delivery: safe to retry below.

    with db:
        db.execute(
            """INSERT INTO shipment_notifications
               (idempotency_key, shipment_id, order_id, milestone, tracking_number, evidence_sha256, state, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, 'sending', ?)
               ON CONFLICT(idempotency_key) DO UPDATE SET state='sending', updated_at=excluded.updated_at""",
            (key, evidence['shipment_id'], evidence['order_id'], evidence['milestone'],
             evidence.get('tracking_number', ''), event['evidence_sha256'], now),
        )

    try:
        response = deliver(evidence['order_id'], event)
    except TimeoutError:
        with db:
            db.execute("UPDATE shipment_notifications SET state='ambiguous', updated_at=? WHERE idempotency_key=?",
                       (datetime.now(timezone.utc).isoformat(), key))
        return dict(status='ambiguous_review_required', idempotency_key=key, event_key=key, provider_message_id=None)
    except Exception:
        with db:
            db.execute("UPDATE shipment_notifications SET state='failed', updated_at=? WHERE idempotency_key=?",
                       (datetime.now(timezone.utc).isoformat(), key))
        raise

    woo_status = response.get('status') if isinstance(response, dict) else None
    if woo_status == 'ambiguous':
        with db:
            db.execute("UPDATE shipment_notifications SET state='ambiguous', updated_at=? WHERE idempotency_key=?",
                       (datetime.now(timezone.utc).isoformat(), key))
        return dict(
            status='ambiguous_review_required',
            prior_status=response.get('prior_status'),
            idempotency_key=key,
            event_key=key,
            provider_message_id=None,
            email_sent=False,
        )
    if woo_status == 'duplicate':
        prior = response.get('prior_status')
        final_state = prior if prior in ('sent', 'recorded') else 'recorded'
    elif woo_status in ('sent', 'recorded'):
        final_state = woo_status
    else:
        final_state = 'sent' if event['send_email'] else 'recorded'

    email_id = response.get('email_id') if isinstance(response, dict) else None
    receipt_id = f"woo:{email_id or 'event'}:{key}"
    with db:
        db.execute(
            "UPDATE shipment_notifications SET state=?, provider_message_id=?, updated_at=? WHERE idempotency_key=?",
            (final_state, receipt_id, datetime.now(timezone.utc).isoformat(), key),
        )
    return dict(
        status='duplicate' if woo_status == 'duplicate' else final_state,
        idempotency_key=key,
        event_key=key,
        provider_message_id=receipt_id,
        email_id=email_id,
        email_sent=bool(response.get('email_sent')) if isinstance(response, dict) else (final_state == 'sent'),
        event=event,
    )


def sync_order_notifications(db: sqlite3.Connection, order_snapshot: dict, *,
                             cutoff_iso: str, deliver, reconcile=None, enabled: bool = False,
                             require_pickup_scheduled: bool = True,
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
                cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                require_order_created_at=require_order_created_at,
            ))
    if order_snapshot.get('first_assigned_unit_code') and order_snapshot.get('first_assigned_at'):
        results.append(dispatch_notification(
            db, order_snapshot, 'preparing',
            cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
            require_order_created_at=require_order_created_at,
        ))
    for box in order_snapshot.get('boxes', []):
        merged = {
            'order_id': order_snapshot['order_id'],
            'order_created_at': order_snapshot.get('order_created_at'),
            'fulfillment_method': order_snapshot.get('fulfillment_method', 'shipping'),
            'cancelled': order_snapshot.get('cancelled') or box.get('cancelled'),
            'refunded': order_snapshot.get('refunded') or box.get('refunded'),
            'send_delivered_email': send_delivered_email,
            **box,
        }
        box_method = str(merged.get('fulfillment_method') or merged.get('method') or 'shipping').strip().lower()
        merged['fulfillment_method'] = box_method
        if box_method == 'pickup':
            if merged.get('preparation') == 'ready' and merged.get('packaged_at'):
                results.append(dispatch_notification(
                    db, merged, 'ready_for_customer_pickup',
                    cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                    require_order_created_at=require_order_created_at,
                ))
            if (merged.get('delivered_at') or merged.get('handoff_at')) and merged.get('delivery_evidence'):
                results.append(dispatch_notification(
                    db, merged, 'customer_collected',
                    cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                    require_order_created_at=require_order_created_at,
                ))
            continue
        if box_method == 'local_delivery':
            if merged.get('preparation') == 'ready' and merged.get('packaged_at'):
                results.append(dispatch_notification(
                    db, merged, 'packaged',
                    cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                    require_order_created_at=require_order_created_at,
                ))
            if merged.get('handoff_at'):
                results.append(dispatch_notification(
                    db, merged, 'local_delivery_started',
                    cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                    require_order_created_at=require_order_created_at,
                ))
            if merged.get('delivered_at') and merged.get('delivery_evidence'):
                results.append(dispatch_notification(
                    db, merged, 'local_delivery_completed',
                    cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                    require_order_created_at=require_order_created_at,
                ))
            continue
        # Commercial carrier shipping lifecycle
        if merged.get('preparation') == 'ready' and merged.get('packaged_at'):
            results.append(dispatch_notification(
                db, merged, 'packaged',
                cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                require_order_created_at=require_order_created_at,
            ))
        if (merged.get('postage_mode') in ('production', 'manual')
                and merged.get('print_state') == 'confirmed'
                and (not require_pickup_scheduled or merged.get('pickup_scheduled_date') or merged.get('dropoff_planned'))):
            results.append(dispatch_notification(
                db, merged, 'ready_for_pickup',
                cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                require_pickup_scheduled=require_pickup_scheduled,
                require_order_created_at=require_order_created_at,
            ))
        if merged.get('handoff_at'):
            results.append(dispatch_notification(
                db, merged, 'carrier_handover',
                cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                require_order_created_at=require_order_created_at,
            ))
        if merged.get('delivered_at') and merged.get('delivery_evidence'):
            results.append(dispatch_notification(
                db, merged, 'delivered',
                cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                require_order_created_at=require_order_created_at,
            ))
    return results


def named_items(line_quantities, woo_lines):
    """Resolve exact order-line identity; never guess names from inventory codes."""
    items = []
    for line_id, quantity in line_quantities:
        row = woo_lines.get(str(line_id))
        if (not row or not str(row.get('name') or '').strip()
                or not 0 < quantity <= int(row['quantity'])):
            raise NotificationBlocked('Missing or inconsistent Woo order line for notification')
        items.append(dict(name=row['name'], quantity=quantity))
    return items


def _main():
    import argparse
    import os
    from pathlib import Path
    from private_config import read_private_json

    parser = argparse.ArgumentParser(description='WooCommerce-native fulfillment event notification synchronizer.')
    parser.add_argument('command', choices=('sync', 'verify-config'))
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--ledger', type=Path)
    args = parser.parse_args()
    cfg = read_private_json(args.config, expected_credential_names={'commerce-notifications.json'})
    if args.command == 'verify-config':
        woo_origin = _validate_woo_origin(cfg.get('woo_origin', ''))
        print(json.dumps({
            'ok': True,
            'enabled': bool(cfg.get('enabled')),
            'transport': 'woocommerce_native',
            'woo_origin': woo_origin,
            'cutoff_iso': cfg.get('cutoff_iso'),
            'site_key': cfg.get('site_key'),
            'require_pickup_scheduled': bool(cfg.get('require_pickup_scheduled', True)),
            'send_delivered_email': bool(cfg.get('send_delivered_email', False)),
        }))
        return
    if cfg.get('enabled') is not True:
        print(json.dumps({'ok': True, 'enabled': False, 'dispatched': []}))
        return
    if not args.ledger:
        parser.error('--ledger is required for sync')
    woo_origin = _validate_woo_origin(cfg.get('woo_origin', ''))
    woo_auth = os.environ['WOO_AUTHORIZATION']
    deliver, reconcile = woo_event_transport(woo_origin, woo_auth)

    import psycopg
    conn = sqlite3.connect(str(args.ledger))
    try:
        init_ledger(conn)
        dispatched = []
        with psycopg.connect(os.environ['COMMERCE_LIVE_MP_DSN']) as pg:
            site = cfg.get('site_key', 'danks.store')
            orders = pg.execute(
                """SELECT o.external_order_id, o.status, o.snapshot,
                          min(a.assigned_at) AS first_assigned_at,
                          min(a.product_code) AS first_unit_code,
                          count(a.reference) AS total_assigned_units
                   FROM public.mp_commerce_orders o
                   LEFT JOIN public.mp_commerce_inventory_assignments a
                     ON (a.provider, a.site_key, a.external_order_id) = (o.provider, o.site_key, o.external_order_id)
                   WHERE o.provider = 'woocommerce' AND o.site_key = %s
                     AND o.reservation_confirmed
                   GROUP BY o.external_order_id, o.status, o.snapshot
                   ORDER BY o.external_order_id::bigint DESC LIMIT 100""",
                (site,),
            ).fetchall()
            for order_id, status, snapshot, first_assigned_at, first_unit_code, _total_assigned in orders:
                order_created_iso = snapshot.get('source_created_gmt')
                if order_created_iso:
                    try:
                        created = datetime.fromisoformat(order_created_iso.replace('Z', '+00:00'))
                        if created.tzinfo is None:
                            from datetime import timezone
                            created = created.replace(tzinfo=timezone.utc)
                        order_created_iso = created.isoformat()
                    except (ValueError, AttributeError, TypeError):
                        continue
                try:
                    _check_order_cutoff({'order_created_at': order_created_iso}, cfg['cutoff_iso'], required=True)
                except NotificationBlocked:
                    continue

                if status in ('cancelled', 'refunded', 'failed') or snapshot.get('refunds'):
                    continue
                try:
                    remote = _woo_rootedops_request(
                        woo_origin, woo_auth, 'GET',
                        f'/orders/{quote(str(order_id), safe="")}/fulfillment-events',
                    )
                    if not isinstance(remote, dict) or not isinstance(remote.get('order_lines'), list):
                        raise NotificationBlocked('Malformed Woo fulfillment-events order_lines response')
                    woo_lines = {str(row['line_id']): row for row in remote['order_lines'] if isinstance(row, dict) and row.get('line_id') is not None}
                    order_items = named_items(
                        [(str(row['line_id']), int(row['quantity'])) for row in snapshot.get('lines', [])],
                        woo_lines,
                    )
                    total_ordered_units = sum(item['quantity'] for item in order_items)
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
                                  (SELECT count(*) FROM public.mp_shipping_box_units u WHERE u.box_id = b.id),
                                  b.method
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
                         prep_at, confirm_at, note_at, unit_count, box_method) = row
                        unit_rows = pg.execute(
                            """SELECT a.line_id, count(*)::int
                               FROM public.mp_shipping_box_units u
                               JOIN public.mp_commerce_inventory_assignments a
                                 ON (a.provider, a.site_key, a.reference) = (u.provider, u.site_key, u.assignment_reference)
                               WHERE u.box_id = %s::uuid
                                 AND a.external_order_id = %s
                               GROUP BY a.line_id ORDER BY a.line_id""",
                            (bid, order_id),
                        ).fetchall()
                        box_items = named_items(unit_rows, woo_lines)
                        if sum(item['quantity'] for item in box_items) != int(unit_count or 0):
                            raise NotificationBlocked('Box assignment quantity differs from order lines')
                        manual_date = re.match(r'^(\d{4}-\d{2}-\d{2}) · ', pnote or '')
                        dropoff_planned = bool(pnote and re.search(r'drop[- ]?off|post office', pnote, re.IGNORECASE))
                        scheduled_date = pk_date or (manual_date.group(1) if manual_date else None)
                        partial = total_ordered_units > 0 and int(unit_count or 0) > 0 and int(unit_count) < total_ordered_units
                        is_carrier = (box_method or 'shipping') == 'shipping'
                        boxes.append(dict(
                            shipment_id=ref,
                            fulfillment_method=box_method or 'shipping',
                            preparation=prep,
                            packaged_at=(prep_at or created_at).isoformat() if (prep_at or created_at) else None,
                            postage_mode=('production' if cenv == 'production' else ('manual' if cenv == 'manual_actual' else None)) if is_carrier else None,
                            carrier=(carrier or 'USPS') if is_carrier else '',
                            service=(service or '') if is_carrier else '',
                            tracking_number=(tracking or '') if is_carrier else '',
                            print_state=pstate if is_carrier else 'unqueued',
                            print_confirmed_at=(confirm_at or created_at).isoformat() if (is_carrier and (confirm_at or created_at)) else None,
                            pickup_scheduled_date=scheduled_date if is_carrier else None,
                            pickup_confirmation=(pk_conf or (pnote if manual_date else None)) if is_carrier else None,
                            dropoff_planned=dropoff_planned if is_carrier else False,
                            pickup_recorded_at=(note_at or confirm_at or created_at).isoformat() if (is_carrier and (note_at or confirm_at or created_at)) else None,
                            handoff_at=handover_at.isoformat() if handover_at else None,
                            delivered_at=delivered_at.isoformat() if delivered_at else None,
                            delivery_evidence=dnote,
                            partial_shipment=partial,
                            all_order_units_delivered=all_delivered,
                            box_contents=box_items,
                        ))
                    order_method = boxes[0]['fulfillment_method'] if boxes else str(snapshot.get('delivery_method') or 'shipping')
                    if order_method not in FULFILLMENT_METHODS:
                        order_method = 'shipping'
                    snap = dict(
                        order_id=order_id,
                        order_created_at=order_created_iso,
                        fulfillment_method=order_method,
                        payment_mode='zero_balance' if str(snapshot.get('total', '')) in ('0', '0.00') else 'paid',
                        order_items=order_items,
                        cancelled=status == 'cancelled',
                        refunded=bool(snapshot.get('refunds')),
                        first_assigned_unit_code=first_unit_code,
                        first_assigned_at=first_assigned_at.isoformat() if first_assigned_at else None,
                        assigned_contents=order_items,
                        boxes=boxes,
                    )
                    dispatched.extend(sync_order_notifications(
                        conn, snap, cutoff_iso=cfg['cutoff_iso'], deliver=deliver, reconcile=reconcile,
                        enabled=True,
                        require_pickup_scheduled=bool(cfg.get('require_pickup_scheduled', True)),
                        require_order_created_at=True,
                        send_delivered_email=bool(cfg.get('send_delivered_email', False)),
                    ))
                except (NotificationBlocked, KeyError, TypeError, ValueError, OSError):
                    continue
        print(json.dumps({'ok': True, 'enabled': True, 'transport': 'woocommerce_native', 'dispatched': dispatched}, default=str))
    finally:
        conn.close()


if __name__ == '__main__':
    _main()
