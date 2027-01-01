"""Customer order and shipment fulfillment event synchronization (#255 / #258 / Release B).

Architecture:
- MushroomProcess is authoritative for physical fulfillment events and per-box contents.
- RootedOps validates milestone evidence, enforces historical order/event cutoffs, tracks
  durable idempotency/reconciliation state, and delivers authenticated server-side events
  to WooCommerce (`/wp-json/rootedops/v1/orders/{id}/fulfillment-events`).
- WooCommerce (`wordpress/dank-mu-plugins/rootedops-fulfillment.php`) owns customer-facing
  commerce emails (`WC_Email_RootedOps_*` + native WooCommerce order emails), customer
  identity, templates, branding, and the site's configured WordPress mailer.

Milestones include:
- `order_received`: records intake metadata without duplicating native WooCommerce order
  confirmation emails.
- `preparing`: triggered ONLY when the first physical inventory unit is assigned in
  MushroomProcess (`first_assigned_at`). Never triggered merely by reservation or payment.
- `packaged`: records box preparation metadata without duplicating ready-for-shipment email.
- `ready_for_customer_pickup`, `customer_collected`: prepared pickup package and recorded collection.
- `ready_for_local_delivery`, `local_delivery_started`, `local_delivery_completed`: our own delivery.
- `ready_for_pickup` (alias `ready_for_shipment`): packed box with valid production or
  manual postage, physically confirmed usable label (`print_state == 'confirmed'`), and
  (when required) scheduled carrier pickup or planned drop-off.
- `carrier_handover` (alias `shipped`): actual confirmed carrier custody (`handoff_at`).
  Never triggered merely by label purchase, print, or scheduled pickup.

A milestone that is no longer news is recorded in WooCommerce without an email: it is older than
`max_event_age_hours`, or a later step has already overtaken it. Restarting a stopped worker
therefore never tells customers about steps that are long past.
- `delivered`: verified delivery evidence (`delivered_at` + evidence); email is opt-in
  (`send_delivered_email`, default false) and honors WooCommerce email settings.
"""
from datetime import datetime, timedelta, timezone
from functools import partial
import hashlib
import json
import re
import sqlite3
import subprocess
from urllib.parse import quote

from completion_clearance import cash_digest
from isolated_target import resolve as resolve_destination

MILESTONES = (
    'order_received',
    'preparing',
    'packaged',
    'ready_for_pickup',
    'carrier_handover',
    'delivered',
    'ready_for_customer_pickup',
    'customer_collected',
    'ready_for_local_delivery',
    'local_delivery_started',
    'local_delivery_completed',
    'order_completed',
)
DEFAULT_MAX_EVENT_AGE_HOURS = 24
FULFILLMENT_METHODS = ('shipping', 'local_delivery', 'pickup')
ORDER_FULFILLMENT_METHODS = FULFILLMENT_METHODS + ('mixed',)
ORDER_LEVEL_MILESTONES = ('order_received', 'preparing', 'order_completed')
# 'cash' has a posted receipt. 'cash_due' is an accepted order that nobody has paid yet: it is never completed.
SETTLED_PAYMENTS = ('paid', 'zero_balance', 'cash')
ADVERSE_ORDER_STATUSES = ('cancelled', 'refunded', 'failed', 'on-hold', 'pending')
CARRIER_MILESTONES = ('ready_for_pickup', 'carrier_handover', 'delivered')
LOCAL_DELIVERY_MILESTONES = ('ready_for_local_delivery', 'local_delivery_started', 'local_delivery_completed')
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


class WooConflict(RuntimeError):
    """WooCommerce refused the event itself, so sending the same event again cannot help."""


def normalize_milestone(milestone: str) -> str:
    return MILESTONE_ALIASES.get(milestone, milestone)


def _method_from_shipping_identifier(raw: str) -> str:
    token = (raw or '').strip().lower()
    if not token:
        return ''
    if token == 'pickup' or token.startswith('pickup_location') or token.startswith('local_pickup'):
        return 'pickup'
    if token == 'local_delivery' or token.startswith('szbd-shipping-method') or token.startswith('local_delivery'):
        return 'local_delivery'
    if token == 'shipping':
        return 'shipping'
    return ''


def resolve_order_fulfillment_method(boxes=None, assignment_methods=None, snapshot=None) -> str:
    """Resolve order-level fulfillment method deterministically without defaulting pickup/local orders to shipping.

    Precedence:
    1. Distinct persisted box methods (returns 'mixed' when an order spans multiple methods).
    2. Distinct persisted inventory assignment delivery_method values (available immediately on first assignment,
       before any shipping box exists).
    3. Checkout snapshot metadata (explicit delivery_method, channel_tax_evidence, or shipping_lines/methods).
    4. Default 'shipping'.
    """
    box_methods = []
    for box in (boxes or ()):
        if not isinstance(box, dict):
            continue
        m = str(box.get('fulfillment_method') or box.get('method') or '').strip().lower()
        if m in FULFILLMENT_METHODS and m not in box_methods:
            box_methods.append(m)
    if len(box_methods) > 1:
        return 'mixed'
    if len(box_methods) == 1:
        return box_methods[0]

    assigned = []
    for raw in (assignment_methods or ()):
        m = str(raw or '').strip().lower()
        if m in FULFILLMENT_METHODS and m not in assigned:
            assigned.append(m)
    if len(assigned) > 1:
        return 'mixed'
    if len(assigned) == 1:
        return assigned[0]

    if isinstance(snapshot, dict):
        direct = _method_from_shipping_identifier(str(snapshot.get('delivery_method') or ''))
        if direct:
            return direct
        cte = snapshot.get('channel_tax_evidence')
        if isinstance(cte, dict):
            for key in ('shipping_method', 'channel'):
                detected = _method_from_shipping_identifier(str(cte.get(key) or ''))
                if detected:
                    return detected
        for list_key in ('shipping_lines', 'shipping_methods'):
            entries = snapshot.get(list_key)
            if isinstance(entries, list):
                detected_methods = []
                for entry in entries:
                    if isinstance(entry, dict):
                        candidate = str(entry.get('method_id') or entry.get('id') or entry.get('method') or '')
                    else:
                        candidate = str(entry or '')
                    detected = _method_from_shipping_identifier(candidate)
                    if detected and detected not in detected_methods:
                        detected_methods.append(detected)
                if len(detected_methods) > 1:
                    return 'mixed'
                if len(detected_methods) == 1:
                    return detected_methods[0]
    return 'shipping'


def _normalize_line_quantities(lines) -> list:
    if not isinstance(lines, list) or not lines:
        raise NotificationBlocked('Explicit order line quantities required')
    normalized = []
    seen = set()
    for row in lines:
        if not isinstance(row, dict):
            raise NotificationBlocked('Invalid line quantity entry')
        lid = str(row.get('line_id') or '').strip()
        qty = row.get('quantity')
        if not re.fullmatch(r'[1-9][0-9]*', lid) or isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
            raise NotificationBlocked('Valid positive integer line_id and quantity required')
        if lid in seen:
            raise NotificationBlocked(f'Duplicate line_id {lid} in shipment lines')
        seen.add(lid)
        normalized.append(dict(line_id=lid, quantity=qty))
    normalized.sort(key=lambda r: int(r['line_id']))
    return normalized


def postage_mode(postage, environment):
    return {('purchased', 'production'): 'production',
            ('manual', 'manual_actual'): 'manual'}.get((postage, environment))


def usable_postage(box):
    if box.get('postage_mode') == 'manual':
        return box.get('manual_receipt') is True
    return box.get('postage_mode') == 'production' and box.get('print_state') == 'confirmed'


def box_is_physically_completed(box: dict) -> bool:
    """Return True strictly when a box has reached actual terminal physical fulfillment (never merely ready or in transit)."""
    if not isinstance(box, dict):
        return False
    if box.get('cancelled') or box.get('refunded'):
        return False
    if box.get('preparation') != 'ready':
        return False
    if not (box.get('delivery_evidence') or '').strip():
        return False
    if not (box.get('box_contents') or []):
        return False
    method = str(box.get('fulfillment_method') or box.get('method') or 'shipping').strip().lower()
    if method == 'pickup':
        return bool(box.get('delivered_at'))
    if method == 'local_delivery':
        return bool(box.get('handoff_at') and box.get('delivered_at'))
    if method == 'shipping':
        if box.get('postage_mode') not in ('production', 'manual'):
            return False
        if not usable_postage(box):
            return False
        if not (box.get('handoff_at') and box.get('delivered_at')):
            return False
        try:
            tracking_url(box.get('carrier', ''), box.get('tracking_number', ''))
        except NotificationBlocked:
            return False
        return True
    return False


def build_order_completion_evidence(order_snapshot: dict, *, cutoff_iso: str):
    """Build an authoritative order_completed snapshot if and only if 100% of physical order units are completed.

    Returns None when the order is still in progress (partial/incomplete/in-transit/out-for-delivery/draft/no line IDs).
    """
    if not isinstance(order_snapshot, dict) or order_snapshot.get('disputed'):
        return None
    status = str(order_snapshot.get('order_status') or '').strip().lower()
    if (order_snapshot.get('cancelled') or order_snapshot.get('refunded')
            or order_snapshot.get('on_hold') or status in ADVERSE_ORDER_STATUSES
            or status not in ('processing', 'completed')):
        return None
    if not order_snapshot.get('payment_digest'):
        return None
    payment_mode = order_snapshot.get('payment_mode')
    if payment_mode not in SETTLED_PAYMENTS:
        return None
    raw_order_lines = order_snapshot.get('order_lines')
    boxes = order_snapshot.get('boxes') or []
    if not raw_order_lines or not boxes:
        return None
    try:
        order_lines = _normalize_line_quantities(raw_order_lines)
    except NotificationBlocked:
        return None
    expected_by_line = {row['line_id']: row['quantity'] for row in order_lines}
    actual_by_line = {}
    completed_shipments = []
    latest_ts = None
    latest_dt = None

    for box in boxes:
        if not box_is_physically_completed(box) or not box.get('shipment_id'):
            return None
        raw_box_lines = box.get('box_lines')
        if not raw_box_lines:
            return None
        try:
            box_lines = _normalize_line_quantities(raw_box_lines)
        except NotificationBlocked:
            return None
        ts = str(box.get('delivered_at') or '').strip()
        try:
            _check_cutoff(ts, cutoff_iso, 'order_completed')
            dt = datetime.fromisoformat(ts.replace('Z', '+00:00'))
        except (NotificationBlocked, ValueError):
            return None
        if latest_dt is None or dt > latest_dt:
            latest_dt = dt
            latest_ts = ts
        for row in box_lines:
            actual_by_line[row['line_id']] = actual_by_line.get(row['line_id'], 0) + row['quantity']
        method = str(box.get('fulfillment_method') or box.get('method') or 'shipping').strip().lower()
        tracking = {}
        if method == 'shipping':
            carrier = str(box.get('carrier') or 'USPS').strip().upper()
            tracking_number = str(box.get('tracking_number') or '').strip().upper()
            tracking = dict(
                carrier=carrier,
                service=str(box.get('service') or '').strip(),
                tracking_number=tracking_number,
                tracking_url=tracking_url(carrier, tracking_number),
            )
        completed_shipments.append(dict(
            reference=f"box:{box['shipment_id']}",
            shipment_id=str(box['shipment_id']),
            fulfillment_method=method,
            lines=box_lines,
            tracking=tracking,
            completed_at=ts,
        ))

    if actual_by_line != expected_by_line or not latest_ts:
        return None

    completed_shipments.sort(key=lambda s: s['reference'])
    order_method = resolve_order_fulfillment_method(
        boxes=boxes,
        assignment_methods=order_snapshot.get('assignment_methods'),
        snapshot=order_snapshot,
    )
    items = order_snapshot.get('order_items') or order_snapshot.get('assigned_contents') or []
    return dict(
        order_id=str(order_snapshot['order_id']),
        order_created_at=order_snapshot.get('order_created_at'),
        order_status=status,
        payment_digest=order_snapshot.get('payment_digest'),
        fulfillment_method=order_method,
        payment_mode=payment_mode,
        order_lines=order_lines,
        box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
        completed_shipments=completed_shipments,
        completed_at=latest_ts,
        all_order_units_delivered=True,
    )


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
    if shipment.get('cancelled') or shipment.get('refunded') or shipment.get('on_hold'):
        raise NotificationBlocked('Cancelled, refunded, or on-hold shipment cannot notify')
    raw_order_status = str(shipment.get('order_status') or '').strip().lower()
    if raw_order_status and raw_order_status not in ('processing', 'completed'):
        raise NotificationBlocked(f'Order status {raw_order_status} is ineligible for fulfillment notifications')
    _check_order_cutoff(shipment, cutoff_iso, required=require_order_created_at or canonical in ('order_received', 'order_completed'))
    method = str(shipment.get('fulfillment_method') or shipment.get('method') or 'shipping').strip().lower()
    allowed_methods = ORDER_FULFILLMENT_METHODS if canonical in ORDER_LEVEL_MILESTONES else FULFILLMENT_METHODS
    if method not in allowed_methods:
        raise NotificationBlocked(f'Unsupported fulfillment method: {method}')
    order_id = str(shipment['order_id'])
    order_created_at = (shipment.get('order_created_at') or shipment.get('source_created_gmt') or '').strip() or None

    if canonical == 'order_completed':
        _check_cutoff(order_created_at, cutoff_iso, 'order_completed_order_created')
        event_at = _check_cutoff(shipment.get('completed_at') or shipment.get('event_at'), cutoff_iso, canonical)
        payment_mode = shipment.get('payment_mode')
        if payment_mode not in SETTLED_PAYMENTS:
            raise NotificationBlocked('Verified payment or zero-balance confirmation required for order completion')
        if not shipment.get('all_order_units_delivered'):
            raise NotificationBlocked('All order units must be physically completed before order completion')
        completed_shipments = shipment.get('completed_shipments')
        if not isinstance(completed_shipments, list) or not completed_shipments:
            raise NotificationBlocked('Completed shipment breakdown required for order completion')
        sanitized_shipments = []
        actual_by_line = {}
        seen_refs = set()
        for entry in completed_shipments:
            if not isinstance(entry, dict):
                raise NotificationBlocked('Invalid completed shipment entry')
            ref = str(entry.get('reference') or '').strip()
            if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,120}', ref) or ref in seen_refs:
                raise NotificationBlocked('Unique valid shipment reference required for order completion')
            seen_refs.add(ref)
            s_method = str(entry.get('fulfillment_method') or 'shipping').strip().lower()
            if s_method not in FULFILLMENT_METHODS:
                raise NotificationBlocked(f'Unsupported shipment fulfillment method: {s_method}')
            lines = _normalize_line_quantities(entry.get('lines'))
            for row in lines:
                actual_by_line[row['line_id']] = actual_by_line.get(row['line_id'], 0) + row['quantity']
            tracking = entry.get('tracking') if isinstance(entry.get('tracking'), dict) else {}
            if s_method == 'shipping':
                c = str(tracking.get('carrier') or '').strip().upper()
                tn = str(tracking.get('tracking_number') or '').strip().upper()
                turl = tracking_url(c, tn)
                clean_tracking = dict(
                    carrier=c,
                    service=str(tracking.get('service') or '').strip(),
                    tracking_number=tn,
                    tracking_url=turl,
                )
            else:
                if tracking.get('tracking_number'):
                    raise NotificationBlocked('Non-carrier completed shipments must not include carrier tracking numbers')
                clean_tracking = {}
            sanitized_shipments.append(dict(
                reference=ref,
                shipment_id=str(entry.get('shipment_id') or ref),
                fulfillment_method=s_method,
                lines=lines,
                tracking=clean_tracking,
                completed_at=_check_cutoff(entry.get('completed_at') or event_at, cutoff_iso, canonical),
            ))
        if not shipment.get('order_lines') or not re.fullmatch('[0-9a-f]{64}', shipment.get('payment_digest') or ''):
            raise NotificationBlocked('Matching payment and order lines required')
        if shipment.get('order_lines'):
            expected_lines = _normalize_line_quantities(shipment['order_lines'])
            expected_by_line = {row['line_id']: row['quantity'] for row in expected_lines}
            if actual_by_line != expected_by_line:
                raise NotificationBlocked('Completed shipment line quantities do not match ordered quantities')
        items = shipment.get('box_contents') or shipment.get('order_items') or []
        return dict(
            shipment_id=f'ORDER-{order_id}',
            order_id=order_id,
            order_created_at=order_created_at,
            fulfillment_method=method,
            milestone=canonical,
            payment_mode=payment_mode,
            all_order_units_delivered=True,
            completed_shipments=sanitized_shipments,
            payment_digest=shipment.get('payment_digest'),
            box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
            event_at=event_at,
            send_email=False,
        )

    if canonical == 'order_received':
        event_at = _check_cutoff(order_created_at, cutoff_iso, canonical)
        payment_mode = shipment.get('payment_mode')
        if payment_mode not in SETTLED_PAYMENTS + ('cash_due',):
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
        send_collected = (
            bool(shipment['send_collected_email'])
            if shipment.get('send_collected_email') is not None
            else bool(shipment.get('send_delivered_email', False))
        )
        res = dict(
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
            send_email=send_collected,
        )
        return res

    if canonical in LOCAL_DELIVERY_MILESTONES:
        if method != 'local_delivery':
            raise NotificationBlocked('Local delivery milestone is only valid for local delivery orders')
        items = shipment.get('box_contents') or []
        if not items:
            raise NotificationBlocked('Explicit package contents required for local delivery notification')
        if canonical == 'ready_for_local_delivery':
            if shipment.get('preparation') != 'ready':
                raise NotificationBlocked('Prepared package required before ready-for-local-delivery notification')
            return dict(
                shipment_id=str(shipment['shipment_id']),
                order_id=order_id,
                order_created_at=order_created_at,
                fulfillment_method='local_delivery',
                milestone=canonical,
                partial_shipment=bool(shipment.get('partial_shipment', False)),
                box_contents=[dict(name=str(i['name']), quantity=int(i['quantity'])) for i in items],
                event_at=_check_cutoff(shipment.get('packaged_at'), cutoff_iso, canonical),
                send_email=True,
            )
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
    if not usable_postage(shipment):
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
            send_email=not shipment.get('ready_announced'),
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


def withheld_reason(shipment: dict, evidence: dict, max_age_hours) -> str:
    """Why this email would be out of date, or an empty string."""
    milestone = evidence['milestone']
    if milestone == 'preparing':
        boxes = shipment.get('boxes') or []
        if boxes and shipment.get('all_units_boxed') and all(b.get('handoff_at') or b.get('delivered_at') for b in boxes):
            return 'superseded'
    elif milestone.startswith('ready_for_'):
        if shipment.get('handoff_at') or shipment.get('delivered_at'):
            return 'superseded'
    elif milestone in ('carrier_handover', 'local_delivery_started') and shipment.get('delivered_at'):
        return 'superseded'
    if (milestone in ('carrier_handover', 'local_delivery_started') and shipment.get('handoff_recorded_late')
            or milestone in ('delivered', 'local_delivery_completed', 'customer_collected')
            and shipment.get('delivered_recorded_late')):
        return 'late'
    if max_age_hours is not None:
        happened = datetime.fromisoformat(evidence['event_at'].replace('Z', '+00:00'))
        if happened.tzinfo is None:
            happened = happened.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) - happened > timedelta(hours=max_age_hours):
            return 'late'
    return ''


def event_idempotency_key(evidence: dict) -> str:
    milestone = evidence['milestone']
    if milestone in ORDER_LEVEL_MILESTONES:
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
    if evidence.get('completed_shipments'):
        payload['payment_digest'] = evidence['payment_digest']
        payload['completed_shipments'] = evidence['completed_shipments']
    return payload


def _isolated(destination):
    """The validated isolated destination (isolated_target.resolve), or None for the production pin."""
    return destination if destination is not None and getattr(destination, 'isolated', False) else None


def _validate_woo_origin(origin: str, *, allow_http_loopback: bool = False, destination=None) -> str:
    cleaned = (origin or '').strip().rstrip('/')
    isolated = _isolated(destination)
    if isolated is not None:
        # A host-declared isolated acceptance target accepts only its own declared .test shop,
        # never a production origin or loopback; the production allow-list below is unchanged.
        if cleaned and cleaned == isolated.woo_origin:
            return cleaned
        raise ValueError('Exact declared isolated WooCommerce origin required')
    if cleaned in ALLOWED_WOO_ORIGINS:
        return cleaned
    if allow_http_loopback and LOOPBACK_HTTP_RE.fullmatch(cleaned):
        return cleaned
    raise ValueError('Exact reviewed WooCommerce origin required')


def _woo_rootedops_request(origin: str, authorization: str, method: str, path: str,
                           payload: dict = None, *, allow_http_loopback: bool = False,
                           timeout: int = 30, destination=None) -> dict:
    base = _validate_woo_origin(origin, allow_http_loopback=allow_http_loopback, destination=destination)
    if not authorization or any(ord(c) < 32 for c in authorization):
        raise ValueError('Invalid WooCommerce authorization header')
    proto = '=http' if base.startswith('http://') else '=https'
    argv = [
        'curl', '--disable', '--config', '-', '--silent', '--max-time', str(int(timeout)),
        '--proto', proto, '--header', 'Content-Type: application/json', '-X', method,
    ]
    isolated = _isolated(destination)
    if isolated is not None and isolated.ca_file:
        argv += ['--cacert', isolated.ca_file]
    private_data = ''
    if payload is not None and 'clearance' in payload:
        private_data = 'data-binary = ' + json.dumps(json.dumps(payload, sort_keys=True)) + '\n'
    elif payload is not None:
        argv += ['--data-binary', json.dumps(payload, sort_keys=True)]
    argv += ['--write-out', '\n%{http_code}', base + '/wp-json/rootedops/v1' + path]
    result = subprocess.run(
        argv,
        input='header = ' + json.dumps('Authorization: ' + authorization) + '\n' + private_data,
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
        if any(tok in msg for tok in ('Historical', 'Cancelled', 'refunded', 'ineligible', 'incomplete', 'review')):
            raise NotificationBlocked(msg)
        if 'busy' in msg:
            raise RuntimeError(f'WooCommerce is busy (HTTP 409): {msg}')
        raise WooConflict(f'WooCommerce fulfillment event conflict (HTTP 409): {msg}')
    if code not in ('200', '201'):
        msg = str(parsed.get('message') or f'HTTP {code or "net"}')
        raise RuntimeError(f'WooCommerce fulfillment event failed (HTTP {code or "net"}): {msg}')
    return parsed


def woo_event_transport(origin: str, authorization: str, *, allow_http_loopback: bool = False,
                        timeout: int = 30, destination=None):
    """Return `(deliver, reconcile)` callables targeting `rootedops-fulfillment.php` REST endpoints."""
    base = _validate_woo_origin(origin, allow_http_loopback=allow_http_loopback, destination=destination)

    def deliver(order_id: str, event: dict) -> dict:
        return _woo_rootedops_request(
            base, authorization, 'POST',
            f'/orders/{quote(str(order_id), safe="")}/fulfillment-events',
            event, allow_http_loopback=allow_http_loopback, timeout=timeout, destination=destination,
        )

    def reconcile(order_id: str, event_key: str) -> dict:
        data = _woo_rootedops_request(
            base, authorization, 'GET',
            f'/orders/{quote(str(order_id), safe="")}/fulfillment-events',
            allow_http_loopback=allow_http_loopback, timeout=timeout, destination=destination,
        )
        events = data.get('events') or {}
        if event_key.endswith(':order_completed') and data.get('completion_state') != 'pending':
            if data.get('completion_state') != 'verified' or event_key not in events:
                return dict(found=True, status='sending')
        if event_key in events:
            if event_key.endswith(':order_completed') and data.get('order_status') != 'completed':
                return dict(found=True, status='sending')
            entry = events[event_key]
            if event_key.endswith(':order_completed'):
                return dict(found=True, status=entry.get('status'),
                            evidence_sha256=entry.get('evidence_sha256'))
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


def _matches_completion(db, key, checked):
    """Compare the Woo readback with the original claim, even if the snapshot changed."""
    digest = checked.get('evidence_sha256')
    if (not checked.get('found') or checked.get('status') != 'recorded'
            or not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest)):
        return False
    return db.execute("""SELECT 1 FROM shipment_notifications
        WHERE idempotency_key=? AND evidence_sha256=? AND state != 'sent'""",
        (key, digest)).fetchone() is not None


def dispatch_notification(db: sqlite3.Connection, shipment: dict, milestone: str, *,
                          cutoff_iso: str, deliver, reconcile=None, enabled: bool = False,
                          require_pickup_scheduled: bool = False,
                          require_order_created_at: bool = False, max_age_hours=None) -> dict:
    """Idempotently deliver one validated fulfillment event to WooCommerce (fail-closed when disabled)."""
    if not enabled:
        raise NotificationBlocked('Customer shipment notifications are disabled')
    evidence = validate_milestone_evidence(
        shipment, milestone, cutoff_iso=cutoff_iso,
        require_pickup_scheduled=require_pickup_scheduled,
        require_order_created_at=require_order_created_at,
    )
    withheld = withheld_reason(shipment, evidence, max_age_hours) if evidence.get('send_email') else ''
    if withheld:
        evidence['send_email'] = False
    event = build_fulfillment_event(evidence, cutoff_iso=cutoff_iso)
    if withheld:
        event['email_withheld'] = withheld
    key = event['event_key']
    now = datetime.now(timezone.utc).isoformat()
    init_ledger(db)
    existing = db.execute(
        'SELECT state, provider_message_id FROM shipment_notifications WHERE idempotency_key=?', (key,)
    ).fetchone()
    if existing:
        state, msg_id = existing
        if state in ('sent', 'recorded'):
            if milestone == 'order_completed':
                checked = reconcile(evidence['order_id'], key) if reconcile else {}
                if not _matches_completion(db, key, checked):
                    return dict(status='completion_conflict', order_id=evidence['order_id'])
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
                if milestone == 'order_completed' and not _matches_completion(db, key, checked):
                    return dict(status='completion_conflict', order_id=evidence['order_id'])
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
               ON CONFLICT(idempotency_key) DO UPDATE SET state='sending', updated_at=excluded.updated_at,
                 evidence_sha256=excluded.evidence_sha256""",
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

    if milestone == 'order_completed' and (not isinstance(response, dict) or response.get('order_status') != 'completed'):
        raise NotificationBlocked('Woo status readback required')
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
        if milestone == 'order_completed':
            checked = reconcile(evidence['order_id'], key) if reconcile else {}
            if not _matches_completion(db, key, checked):
                return dict(status='completion_conflict', order_id=evidence['order_id'])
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
    out = dict(
        status='duplicate' if woo_status == 'duplicate' else final_state,
        idempotency_key=key,
        event_key=key,
        provider_message_id=receipt_id,
        email_id=email_id,
        email_sent=bool(response.get('email_sent')) if isinstance(response, dict) else (final_state == 'sent'),
        event=event,
        **({'email_withheld': withheld} if withheld else {}),
    )
    if isinstance(response, dict):
        for extra in ('order_status', 'previous_order_status', 'order_completed', 'woo_completed_email_suppressed'):
            if extra in response:
                out[extra] = response[extra]
    return out


def sync_order_notifications(db: sqlite3.Connection, order_snapshot: dict, *,
                             cutoff_iso: str, deliver, reconcile=None, enabled: bool = False,
                             require_pickup_scheduled: bool = True,
                             require_order_created_at: bool = True,
                             send_delivered_email: bool = False,
                             send_collected_email=None,
                             complete_orders: bool = False, max_age_hours=None) -> list:
    """Evaluate all eligible milestones for one order and its boxes in lifecycle order."""
    if not enabled:
        raise NotificationBlocked('Customer shipment notifications are disabled')
    # Enforce order creation cutoff up front so historical orders never emit new emails
    # merely because handover or delivery is recorded after the cutoff.
    _check_order_cutoff(order_snapshot, cutoff_iso, required=require_order_created_at)
    results = []
    effective_method = str(order_snapshot.get('fulfillment_method') or '').strip().lower()
    if effective_method not in ORDER_FULFILLMENT_METHODS:
        effective_method = resolve_order_fulfillment_method(
            boxes=order_snapshot.get('boxes'),
            assignment_methods=order_snapshot.get('assignment_methods'),
            snapshot=order_snapshot,
        )
    order_ctx = dict(order_snapshot, fulfillment_method=effective_method)
    init_ledger(db)
    dispatch = partial(dispatch_notification, max_age_hours=max_age_hours)
    if order_ctx.get('order_created_at') and order_ctx.get('payment_mode') in SETTLED_PAYMENTS + ('cash_due',):
        if order_ctx.get('order_items') or order_ctx.get('assigned_contents'):
            results.append(dispatch(
                db, order_ctx, 'order_received',
                cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                require_order_created_at=require_order_created_at,
            ))
    if order_ctx.get('first_assigned_unit_code') and order_ctx.get('first_assigned_at'):
        results.append(dispatch(
            db, order_ctx, 'preparing',
            cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
            require_order_created_at=require_order_created_at,
        ))
    resolved_collected = bool(send_collected_email) if send_collected_email is not None else bool(send_delivered_email)
    for box in order_ctx.get('boxes', []):
        merged = {
            'order_id': order_ctx['order_id'],
            'order_created_at': order_ctx.get('order_created_at'),
            'order_status': order_ctx.get('order_status'),
            'fulfillment_method': effective_method if effective_method in FULFILLMENT_METHODS else 'shipping',
            'cancelled': order_ctx.get('cancelled') or box.get('cancelled'),
            'refunded': order_ctx.get('refunded') or box.get('refunded'),
            'on_hold': order_ctx.get('on_hold') or box.get('on_hold'),
            'send_delivered_email': send_delivered_email,
            'send_collected_email': resolved_collected,
            **box,
        }
        box_method = str(merged.get('fulfillment_method') or merged.get('method') or 'shipping').strip().lower()
        merged['fulfillment_method'] = box_method
        if box_method == 'pickup':
            if merged.get('preparation') == 'ready' and merged.get('packaged_at'):
                results.append(dispatch(
                    db, merged, 'ready_for_customer_pickup',
                    cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                    require_order_created_at=require_order_created_at,
                ))
            if (merged.get('delivered_at')) and merged.get('delivery_evidence'):
                results.append(dispatch(
                    db, merged, 'customer_collected',
                    cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                    require_order_created_at=require_order_created_at,
                ))
            continue
        if box_method == 'local_delivery':
            if merged.get('preparation') == 'ready' and merged.get('packaged_at'):
                results.append(dispatch(
                    db, merged, 'ready_for_local_delivery',
                    cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                    require_order_created_at=require_order_created_at,
                ))
            if merged.get('handoff_at'):
                results.append(dispatch(
                    db, merged, 'local_delivery_started',
                    cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                    require_order_created_at=require_order_created_at,
                ))
            if merged.get('delivered_at') and merged.get('delivery_evidence'):
                results.append(dispatch(
                    db, merged, 'local_delivery_completed',
                    cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                    require_order_created_at=require_order_created_at,
                ))
            continue
        # Commercial carrier shipping lifecycle
        # After a tracking correction, the handover email carries the new number. Do not also tell the customer
        # again that a package already with the carrier is waiting for pickup.
        merged['ready_announced'] = bool(merged.get('handoff_at')) and db.execute(
            """SELECT 1 FROM shipment_notifications WHERE shipment_id=? AND milestone='ready_for_pickup'
               AND tracking_number<>? AND state IN ('sent','recorded')""",
            (str(merged.get('shipment_id')), str(merged.get('tracking_number') or '').strip().upper())).fetchone() is not None
        if merged.get('preparation') == 'ready' and merged.get('packaged_at'):
            results.append(dispatch(
                db, merged, 'packaged',
                cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                require_order_created_at=require_order_created_at,
            ))
        if (merged.get('postage_mode') in ('production', 'manual')
                and usable_postage(merged)
                and (not require_pickup_scheduled or merged.get('pickup_scheduled_date') or merged.get('dropoff_planned'))):
            results.append(dispatch(
                db, merged, 'ready_for_pickup',
                cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                require_pickup_scheduled=require_pickup_scheduled,
                require_order_created_at=require_order_created_at,
            ))
        if merged.get('handoff_at'):
            results.append(dispatch(
                db, merged, 'carrier_handover',
                cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                require_order_created_at=require_order_created_at,
            ))
        if merged.get('delivered_at') and merged.get('delivery_evidence'):
            results.append(dispatch(
                db, merged, 'delivered',
                cutoff_iso=cutoff_iso, deliver=deliver, reconcile=reconcile, enabled=True,
                require_order_created_at=require_order_created_at,
            ))

    # An order that needs no payment is completed only under its own policy (zero_balance_completion).
    if complete_orders and order_ctx.get('payment_mode') == 'paid' and order_ctx.get('order_status') == 'processing':
        # Woo selects the email policy from durable terminal receipts.
        completion = build_order_completion_evidence(order_ctx, cutoff_iso=cutoff_iso)
        if completion is not None:
            results.append(dispatch(
                db, completion, 'order_completed',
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


def _load_order_snapshots(pg, cfg: dict, woo_origin: str, woo_auth: str, *, order_ids=None,
                          allow_http_loopback: bool = False, destination=None, failures=None):
    """Load post-cutoff, active order snapshots from MushroomProcess paired with WooCommerce remote state."""
    site = cfg.get('site_key', 'danks.store')
    params = [site]
    extra_where = ''
    if order_ids:
        extra_where = ' AND o.external_order_id = ANY(%s)'
        params.append([str(oid) for oid in order_ids])
    orders = pg.execute(
        f"""SELECT o.external_order_id, o.status, o.snapshot,
                   min(a.assigned_at) AS first_assigned_at,
                   min(a.product_code) AS first_unit_code,
                   count(a.reference) AS total_assigned_units,
                   array_agg(DISTINCT a.delivery_method) FILTER (WHERE a.delivery_method IS NOT NULL) AS assignment_methods
            FROM public.mp_commerce_orders o
            LEFT JOIN public.mp_commerce_inventory_assignments a
              ON (a.provider, a.site_key, a.external_order_id) = (o.provider, o.site_key, o.external_order_id)
            WHERE o.provider = 'woocommerce' AND o.site_key = %s
              AND o.reservation_confirmed{extra_where}
            GROUP BY o.external_order_id, o.status, o.snapshot
            ORDER BY o.external_order_id::bigint DESC""",
        tuple(params),
    ).fetchall()
    loaded = []
    for order_id, status, snapshot, first_assigned_at, first_unit_code, _total_assigned, assignment_methods in orders:
        order_created_iso = snapshot.get('source_created_gmt')
        if order_created_iso:
            try:
                created = datetime.fromisoformat(order_created_iso.replace('Z', '+00:00'))
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                order_created_iso = created.isoformat()
            except (ValueError, AttributeError, TypeError):
                continue
        try:
            _check_order_cutoff({'order_created_at': order_created_iso}, cfg['cutoff_iso'], required=True)
        except NotificationBlocked:
            continue

        if status not in ('processing', 'completed') or snapshot.get('refunds') or snapshot.get('disputed') or snapshot.get('chargeback'):
            continue
        try:
            remote = _woo_rootedops_request(
                woo_origin, woo_auth, 'GET',
                f'/orders/{quote(str(order_id), safe="")}/fulfillment-events',
                allow_http_loopback=allow_http_loopback, destination=destination,
            )
            if not isinstance(remote, dict) or not isinstance(remote.get('order_lines'), list):
                raise NotificationBlocked('Malformed Woo fulfillment-events order_lines response')
            remote_status = str(remote.get('order_status') or '').strip().lower()
            if remote_status in ADVERSE_ORDER_STATUSES or remote_status not in ('processing', 'completed'):
                continue
            woo_lines = {str(row['line_id']): row for row in remote['order_lines'] if isinstance(row, dict) and row.get('line_id') is not None}
            raw_lines = [(str(row['line_id']), int(row['quantity'])) for row in snapshot.get('lines', [])]
            order_items = named_items(raw_lines, woo_lines)
            order_lines = [dict(line_id=lid, quantity=qty) for lid, qty in raw_lines]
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
                          b.method,
                          coalesce(btrim(b.carrier_reference),'') <> '' AND b.postage_amount >= 0
                          AND (b.postage='manual' OR (b.carrier_receipt IS NOT NULL AND b.last_error IS NULL)),
                          b.handover_occurred_date < (b.handover_recorded_at AT TIME ZONE 'UTC')::date - 1,
                          b.delivered_occurred_date < (b.delivered_recorded_at AT TIME ZONE 'UTC')::date - 1
                   FROM public.mp_shipping_boxes b
                   WHERE b.provider = 'woocommerce' AND b.site_key = %s AND b.external_order_id = %s
                   ORDER BY b.created_at, b.id""",
                (site, order_id),
            ).fetchall()

            def _row_completed(r):
                method = (r[20] or 'shipping').strip().lower()
                if method == 'pickup':
                    return (r[10] is not None) and bool((r[11] or '').strip())
                return r[9] is not None and r[10] is not None and bool((r[11] or '').strip())

            delivered_units = sum(int(r[19] or 0) for r in box_rows if _row_completed(r))
            all_delivered = total_ordered_units > 0 and delivered_units == total_ordered_units
            boxes = []
            for row in box_rows:
                (bid, ref, prep, postage, cenv, carrier, service, tracking, pstate,
                 handover_at, delivered_at, dnote, pnote, created_at, pk_date, pk_conf,
                 prep_at, confirm_at, note_at, unit_count, box_method, purchase_verified, handover_past, delivered_past) = row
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
                box_lines = [dict(line_id=str(lid), quantity=int(qty)) for lid, qty in unit_rows]
                if sum(item['quantity'] for item in box_items) != int(unit_count or 0):
                    raise NotificationBlocked('Box assignment quantity differs from order lines')
                manual_date = re.match(r'^(\d{4}-\d{2}-\d{2}) · ', pnote or '')
                dropoff_planned = bool(pnote and re.search(r'drop[- ]?off|post office', pnote, re.IGNORECASE))
                scheduled_date = pk_date or (manual_date.group(1) if manual_date else None)
                is_partial = total_ordered_units > 0 and int(unit_count or 0) > 0 and int(unit_count) < total_ordered_units
                is_carrier = (box_method or 'shipping') == 'shipping'
                boxes.append(dict(
                    shipment_id=ref,
                    fulfillment_method=box_method or 'shipping',
                    preparation=prep,
                    packaged_at=(prep_at or created_at).isoformat() if (prep_at or created_at) else None,
                    postage_mode=postage_mode(postage, cenv) if is_carrier and purchase_verified else None,
                    manual_receipt=purchase_verified is True,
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
                    # Recorded days after it happened. An email now would describe an old step as news.
                    handoff_recorded_late=handover_past is True,
                    delivered_recorded_late=delivered_past is True,
                    delivery_evidence=dnote,
                    partial_shipment=is_partial,
                    all_order_units_delivered=all_delivered,
                    box_contents=box_items,
                    box_lines=box_lines,
                ))
            order_method = resolve_order_fulfillment_method(
                boxes=boxes,
                assignment_methods=assignment_methods,
                snapshot=snapshot,
            )
            receipt_id = None
            if snapshot.get('payment_processor') == 'cash':
                mode, digest, receipt_id = cash_payment(pg, site, order_id, snapshot, remote)
            else:
                mode, digest = completion_payment(pg, site, order_id, snapshot, remote)
            snap = dict(
                payment_digest=digest,
                order_id=order_id,
                order_created_at=order_created_iso,
                order_status=remote_status,
                fulfillment_method=order_method,
                assignment_methods=list(assignment_methods or ()),
                payment_mode=mode,
                total=snapshot.get('total'),
                processor_payment_id=snapshot.get('processor_payment_id'),
                cash_receipt_id=receipt_id,
                order_items=order_items,
                order_lines=order_lines,
                cancelled=status == 'cancelled',
                refunded=bool(snapshot.get('refunds')),
                on_hold=remote_status == 'on-hold',
                first_assigned_unit_code=first_unit_code,
                first_assigned_at=first_assigned_at.isoformat() if first_assigned_at else None,
                assigned_contents=order_items,
                boxes=boxes,
                all_units_boxed=sum(int(r[19] or 0) for r in box_rows) == total_ordered_units,
            )
            loaded.append((snap, remote))
        except (NotificationBlocked, KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
            if failures is not None:  # One unreadable order must not hide itself or stop the others.
                failures.append(dict(order_id=order_id, review=type(exc).__name__))
            continue
    return loaded


def completion_payment(pg, site, order_id, snapshot, remote):
    """Match the admitted payment to the current Woo transaction without logging its ID."""
    total = snapshot.get('total')
    txn = snapshot.get('processor_payment_id') or ''
    mode = 'zero_balance' if total == '0.00' else 'paid'
    if snapshot.get('currency') != 'USD' or not re.fullmatch(r'[0-9]+[.][0-9]{2}', str(total)):
        return mode, None
    digest = hashlib.sha256(f'{txn}|USD|{total}'.encode()).hexdigest()
    if digest != remote.get('payment_digest'):
        return mode, None
    if mode == 'zero_balance':
        if txn or snapshot.get('payment_processor') != 'no_payment_required':
            return mode, None
        rows = pg.execute("""SELECT verified_at IS NOT NULL AND erp_receipt IS NOT NULL
            FROM public.mp_commerce_zero_balance_receipts
            WHERE provider='woocommerce' AND site_key=%s AND external_order_id=%s""", (site, order_id)).fetchall()
    else:
        if not txn or snapshot.get('payment_processor') != 'clover':
            return mode, None
        rows = pg.execute("""SELECT payment_id=%s AND processor='clover'
            AND evidence->>'provider_environment'='production'
            AND evidence->>'state'='captured' AND evidence->>'currency'='USD'
            AND evidence->>'captured_amount'=%s AND evidence->>'refunded_amount'='0.00'
            AND coalesce(evidence->>'disputed','false')='false'
            AND coalesce(evidence->>'chargeback','false')='false'
            FROM public.mp_commerce_payment_matches
            WHERE provider='woocommerce' AND site_key=%s AND external_order_id=%s""",
            (txn, total, site, order_id)).fetchall()
    return mode, digest if rows == [(True,)] else None


def cash_payment(pg, site, order_id, snapshot, remote):
    """Match the posted cash receipt to the one WooCommerce shows. Returns (mode, digest, receipt)."""
    total = str(snapshot.get('total'))
    rows = pg.execute("""SELECT payment_id, evidence->>'state'='received' AND evidence->>'currency'='USD'
        AND (evidence->>'amount')::numeric=%s::numeric AND (evidence->>'refunded_amount')::numeric=0
        FROM public.mp_commerce_payment_matches
        WHERE processor='cash' AND provider='woocommerce' AND site_key=%s AND external_order_id=%s""",
        (total, site, order_id)).fetchall() if re.fullmatch(r'[0-9]+[.][0-9]{2}', total) else []
    if not rows:
        return 'cash_due', None, None
    if len(rows) != 1 or rows[0][1] is not True or snapshot.get('currency') != 'USD':
        return 'cash', None, None
    receipt_id = rows[0][0]
    digest = cash_digest(receipt_id, total)
    return 'cash', digest if digest == remote.get('payment_digest') else None, receipt_id


def saved_completion(db, order_id, remote, apply):
    """Resolve lost replies without replaying Woo hooks or creating missing history."""
    key = f'order:{order_id}:order_completed'
    events = remote.get('events')
    receipt = events.get(key) if isinstance(events, dict) else None
    if (remote.get('completion_state') != 'verified' or not isinstance(receipt, dict)
            or receipt.get('status') != 'recorded' or receipt.get('milestone') != 'order_completed'
            or not re.fullmatch('[0-9a-f]{64}', str(receipt.get('evidence_sha256')))):
        return 'missing_or_invalid_completion'
    row = db.execute('SELECT state,evidence_sha256 FROM shipment_notifications WHERE idempotency_key=?',
                     (key,)).fetchone()
    if not row:
        return 'verified_without_local_claim'
    if row[1] != receipt['evidence_sha256'] or row[0] == 'sent':
        return 'completion_conflict'
    if row[0] == 'recorded':
        return 'already_completed'
    if not apply:
        return 'repair_local_claim'
    with db:
        result = db.execute("""UPDATE shipment_notifications SET state='recorded',updated_at=?
            WHERE idempotency_key=? AND state=? AND evidence_sha256=?""",
            (datetime.now(timezone.utc).isoformat(), key, row[0], row[1]))
    return 'local_claim_repaired' if result.rowcount == 1 else 'completion_conflict'


def ready_completion(snap, remote, cutoff_iso):
    """The exact completion event, once Woo holds a terminal receipt for every package.

    Returns ``(event, terminal_email_sent, completion)``; the event is None while something is missing.
    """
    completion = build_order_completion_evidence(snap, cutoff_iso=cutoff_iso)
    receipts = remote.get('events') or {}
    if completion is None or not isinstance(receipts, dict):
        return None, False, completion
    stages = {'shipping': 'delivered', 'local_delivery': 'local_delivery_completed', 'pickup': 'customer_collected'}
    sent = False
    for box in completion['completed_shipments']:
        stage = stages[box['fulfillment_method']]
        receipt = receipts.get(event_idempotency_key(dict(box, milestone=stage, **box['tracking'])), {})
        if (receipt.get('status') not in ('sent', 'recorded') or receipt.get('milestone') != stage
                or receipt.get('shipment_id') != box['shipment_id'] or receipt.get('event_at') != box['completed_at']):
            return None, False, completion
        sent |= receipt['status'] == 'sent'
    return build_fulfillment_event(validate_milestone_evidence(
        completion, 'order_completed', cutoff_iso=cutoff_iso), cutoff_iso=cutoff_iso), sent, completion


def reconcile_order_completions(db, loaded_orders, *, cutoff_iso, deliver, reconcile, apply=False, clearance=None):
    """Never replay package notifications. Require existing terminal receipts."""
    plan = []
    for snap, remote in loaded_orders:
        completion = build_order_completion_evidence(snap, cutoff_iso=cutoff_iso)
        entry = dict(order_id=snap['order_id'], action='review')
        plan.append(entry)
        if remote.get('order_status') == 'completed':
            entry['action'] = saved_completion(db, snap['order_id'], remote, apply)
            continue
        if remote.get('completion_state') == 'partial_completion':
            entry['action'] = 'partial_completion'
            continue
        if not completion or remote.get('order_status') != 'processing':
            entry['reason'] = 'check_payment_cutoff_and_physical_coverage'
            continue
        receipts = remote.get('events') or {}
        if not isinstance(receipts, dict) or f"order:{snap['order_id']}:order_completed" in receipts:
            continue
        entry['reason'] = 'check_terminal_package_receipts'
        event, sent, _ = ready_completion(snap, remote, cutoff_iso)
        if event is not None:
            entry.pop('reason', None)
            entry['action'] = 'complete_order'
            entry.update(evidence_sha256=event['evidence_sha256'], terminal_email_sent=sent)
            if apply:
                if clearance is None:
                    raise NotificationBlocked('Independent completion review required')
                auth = clearance(event, sent)

                def send(order_id, current):
                    if current != event:
                        raise NotificationBlocked('Completion changed after review')
                    return deliver(order_id, dict(current, clearance=auth))

                result = dispatch_notification(db, completion, 'order_completed', cutoff_iso=cutoff_iso,
                                               deliver=send, reconcile=reconcile, enabled=True,
                                               require_order_created_at=True)
                entry['result'] = result['status']
    return plan


def _audit_connection():
    """Records completion checks through granted functions only. The login itself may default to read only."""
    import os
    import psycopg
    return psycopg.connect(os.environ['COMMERCE_LIVE_MP_DSN'], autocommit=True,
                           options='-c default_transaction_read_only=off')


def _main():
    import argparse
    import os
    from pathlib import Path
    from private_config import read_private_json

    parser = argparse.ArgumentParser(description='WooCommerce-native fulfillment event notification synchronizer.')
    parser.add_argument('command', choices=('sync', 'verify-config', 'reconcile-completions'))
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--ledger', type=Path)
    parser.add_argument('--authorization', type=Path,
                        help='Copy of the activation marker; the configuration must match it')
    parser.add_argument('--order-id', action='append', dest='order_ids', default=None,
                        help='Limit reconcile-completions to specific WooCommerce order ID(s)')
    parser.add_argument('--completion-review', type=Path)
    parser.add_argument('--apply', action='store_true',
                        help='Apply order completion reconciliation (default for reconcile-completions is read-only dry-run)')
    args = parser.parse_args()
    if args.completion_review and (not args.apply or args.command != 'reconcile-completions'):
        parser.error('Completion review is for individual recovery only')
    cfg = read_private_json(args.config, expected_credential_names={'commerce-notifications.json'})
    send_delivered = bool(cfg.get('send_delivered_email', False))
    send_collected = cfg.get('send_collected_email')
    if send_collected is not None:
        send_collected = bool(send_collected)
    max_age = cfg.get('max_event_age_hours', DEFAULT_MAX_EVENT_AGE_HOURS)
    if type(max_age) is not int or not 1 <= max_age <= 168:
        parser.error('max_event_age_hours must be a whole number from 1 to 168')
    if args.authorization:
        from runtime_authorization import require as require_authorization
        require_authorization(args.authorization, args.config, ('notifications',))
    from completion_policy import load as load_completion_policy, load_cash, load_paid, require_current
    try:
        zero_balance = load_completion_policy(cfg)
        paid_policy = load_paid(cfg)
        cash_policy = load_cash(cfg)
        if paid_policy and cfg.get('complete_orders') is not True:
            raise ValueError('paid_completion requires complete_orders and completion_start_iso')
    except ValueError as exc:
        parser.error(str(exc))
    complete_orders = cfg.get('complete_orders') is True
    if complete_orders:
        activation = datetime.fromisoformat(cfg['completion_start_iso'].replace('Z', '+00:00'))
        if not activation.tzinfo or activation < datetime.fromisoformat(cfg['cutoff_iso'].replace('Z', '+00:00')):
            parser.error('completion_start_iso must include timezone and respect notification cutoff')
    if args.command != 'reconcile-completions' and (args.apply or args.order_ids):
        parser.error('Recovery options require reconcile-completions')
    # Production pin unless the config names isolated_target and the host carries the root-owned declaration.
    destination = resolve_destination(cfg)
    isolated = _isolated(destination)
    if isolated is not None and cfg.get('woo_origin') != isolated.woo_origin:
        parser.error('Isolated target configuration must name its declared woo_origin')
    if args.command == 'verify-config':
        woo_origin = _validate_woo_origin(cfg.get('woo_origin', ''), destination=destination)
        print(json.dumps({
            'ok': True,
            'enabled': bool(cfg.get('enabled')),
            'transport': 'woocommerce_native',
            'destination': destination.name,
            'woo_origin': woo_origin,
            'cutoff_iso': cfg.get('cutoff_iso'),
            'site_key': cfg.get('site_key'),
            'require_pickup_scheduled': bool(cfg.get('require_pickup_scheduled', True)),
            'send_delivered_email': send_delivered,
            'max_event_age_hours': max_age,
            'send_collected_email': send_delivered if send_collected is None else send_collected,
            'complete_orders': complete_orders,
            'completion_start_iso': cfg.get('completion_start_iso'),
            'zero_balance_completion': zero_balance and {
                k: zero_balance[k] for k in ('policy_id', 'sha256', 'treatments', 'valid_from', 'valid_through')},
            'paid_completion': paid_policy and {
                k: paid_policy[k] for k in ('policy_id', 'sha256', 'valid_from', 'valid_through')},
            'cash_completion': cash_policy and {
                k: cash_policy[k] for k in ('policy_id', 'sha256', 'valid_from', 'valid_through')},
        }))
        return
    if args.command == 'reconcile-completions':
        if not args.order_ids or len(args.order_ids) != 1 or not re.fullmatch('[1-9][0-9]*', args.order_ids[0]):
            parser.error('Specify exactly one positive --order-id')
        if args.apply and not args.ledger:
            parser.error('--ledger is required when applying reconcile-completions')
        if args.apply and cfg.get('enabled') is not True:
            print(json.dumps({'ok': True, 'enabled': False, 'apply': True, 'plan': []}))
            return
        woo_origin = _validate_woo_origin(cfg.get('woo_origin', ''), destination=destination)
        woo_auth = os.environ['WOO_AUTHORIZATION']
        deliver, reconcile = woo_event_transport(woo_origin, woo_auth, destination=destination)
        import psycopg
        if args.ledger:
            mode = 'rw' if args.apply else 'ro'
            conn = sqlite3.connect(args.ledger.resolve().as_uri() + '?mode=' + mode, uri=True)
        else:
            conn = sqlite3.connect(':memory:')
        try:
            if not args.ledger:
                init_ledger(conn)
            else:
                conn.execute('SELECT idempotency_key,state,evidence_sha256 FROM shipment_notifications LIMIT 0')
            from zero_balance_completion import Records
            with psycopg.connect(os.environ['COMMERCE_LIVE_MP_DSN']) as pg, \
                    _audit_connection() as audit:
                pg.read_only = True
                records = Records(audit, cfg.get('site_key', 'danks.store'))
                loaded = _load_order_snapshots(pg, cfg, woo_origin, woo_auth, order_ids=args.order_ids,
                                               destination=destination)
                if len(loaded) != 1:
                    raise NotificationBlocked('Target unavailable or ineligible. Inspect source records.')
                def clearance(event, sent):
                    from completion_clearance import authorize, authorize_zero_balance, unique_fields
                    if loaded[0][0].get('payment_mode') == 'zero_balance':
                        # No payment exists, so there is no Clover evidence to ask for. A reviewed exception
                        # still needs the active policy and complete MushroomProcess evidence.
                        if zero_balance is None or not args.completion_review or event['order_id'] != args.order_ids[0]:
                            raise NotificationBlocked('Zero-balance completion is not authorized for this target')
                        try:
                            require_current(zero_balance)
                            review = read_private_json(args.completion_review, object_pairs_hook=unique_fields)
                            signed = authorize_zero_balance(event, review, woo_origin, sent, policy=zero_balance['policy_id'])
                        except Exception:
                            raise NotificationBlocked('Current zero-balance clearance unavailable') from None
                        records.save(event['order_id'], 'authorized', policy=zero_balance,
                                     evidence_sha256=event['evidence_sha256'],
                                     reviewer=review['reviewer'], reference=review['reference'])
                        return signed
                    if (isolated is not None or not args.completion_review or cfg.get('site_key') != 'danks.store'
                            or event['order_id'] != args.order_ids[0]):
                        raise NotificationBlocked('Independent payment and dispute review required')
                    try:
                        review = read_private_json(args.completion_review, object_pairs_hook=unique_fields)
                        return authorize(event, review, woo_origin, sent)
                    except Exception:
                        raise NotificationBlocked('Current Clover clearance unavailable') from None

                plan = reconcile_order_completions(conn, loaded, cutoff_iso=cfg['cutoff_iso'],
                                                   deliver=deliver, reconcile=reconcile, apply=args.apply, clearance=clearance)
                if (zero_balance and loaded[0][0].get('payment_mode') == 'zero_balance'
                        and plan[0].get('result') in ('recorded', 'duplicate', 'reconciled_delivered')):
                    records.save(plan[0]['order_id'], 'completed', policy=zero_balance,
                                 evidence_sha256=plan[0]['evidence_sha256'])
            print(json.dumps({
                'ok': True,
                'enabled': bool(cfg.get('enabled')),
                'apply': bool(args.apply),
                'plan': plan,
            }, default=str))
        finally:
            conn.close()
        return

    if cfg.get('enabled') is not True:
        print(json.dumps({'ok': True, 'enabled': False, 'dispatched': []}))
        return
    if not args.ledger:
        parser.error('--ledger is required for sync')
    woo_origin = _validate_woo_origin(cfg.get('woo_origin', ''), destination=destination)
    woo_auth = os.environ['WOO_AUTHORIZATION']
    deliver, reconcile = woo_event_transport(woo_origin, woo_auth, destination=destination)

    import psycopg
    from zero_balance_completion import Records, complete
    import paid_completion
    # Like zero-balance: without a verified activation, notifications run and standing completion stays off.
    standing = bool(args.authorization) and isolated is None and cfg.get('site_key') == 'danks.store'
    standing_paid = paid_policy if standing else None
    standing_cash = cash_policy if standing else None
    # One run at a time, whether the timer or the n8n endpoint started it. The lock ends with the process.
    import fcntl
    lock = open(args.ledger.with_name(args.ledger.name + '.lock'), 'a')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        print(json.dumps({'ok': True, 'enabled': True, 'busy': True, 'dispatched': []}))
        return
    conn = sqlite3.connect(str(args.ledger))
    try:
        init_ledger(conn)
        dispatched = []
        with psycopg.connect(os.environ['COMMERCE_LIVE_MP_DSN']) as pg, \
                _audit_connection() as audit:
            records = None
            if zero_balance:
                # Every missing requirement leaves notifications running and completion off.
                if not args.authorization:
                    dispatched.append(dict(completion='off', reason='activation_not_verified'))
                elif not Records(audit, cfg.get('site_key', 'danks.store')).available():
                    dispatched.append(dict(completion='off', reason='mushroomprocess_migration_103_or_grants_missing'))
                else:
                    records = Records(audit, cfg.get('site_key', 'danks.store'))
            loaded = _load_order_snapshots(pg, cfg, woo_origin, woo_auth, destination=destination, failures=dispatched)
            for snap, _remote in loaded:
                try:
                    if (complete_orders and snap['payment_mode'] == 'paid'
                            and datetime.fromisoformat(snap['order_created_at']) >= activation):
                        if _remote.get('order_status') == 'completed':
                            review = saved_completion(conn, snap['order_id'], _remote, True)
                            if review != 'already_completed':
                                dispatched.append(dict(order_id=snap['order_id'], review=review))
                            continue
                        if _remote.get('completion_state') != 'pending':
                            dispatched.append(dict(order_id=snap['order_id'], review='verify_woo_status_and_receipts'))
                            continue
                    if (standing_cash and snap['payment_mode'] == 'cash' and _remote.get('order_status') == 'completed'):
                        review = saved_completion(conn, snap['order_id'], _remote, True)
                        if review != 'already_completed':
                            dispatched.append(dict(order_id=snap['order_id'], review=review))
                        continue
                    dispatched.extend(sync_order_notifications(
                        conn, snap, cutoff_iso=cfg['cutoff_iso'], deliver=deliver, reconcile=reconcile,
                        enabled=True,
                        require_pickup_scheduled=bool(cfg.get('require_pickup_scheduled', True)),
                        require_order_created_at=True,
                        send_delivered_email=send_delivered,
                        send_collected_email=send_collected, max_age_hours=max_age,
                        complete_orders=not paid_policy and complete_orders
                        and datetime.fromisoformat(snap['order_created_at']) >= activation,
                    ))
                    if (standing_paid and snap['payment_mode'] == 'paid' and _remote.get('order_status') == 'processing'
                            and datetime.fromisoformat(snap['order_created_at']) >= activation):
                        dispatched.append(paid_completion.complete(
                            conn, snap, _remote, policy=standing_paid, origin=woo_origin, cutoff_iso=cfg['cutoff_iso'],
                            deliver=deliver, reconcile=reconcile))
                    if standing_cash and snap['payment_mode'] == 'cash' and _remote.get('order_status') == 'processing':
                        dispatched.append(paid_completion.complete_cash(
                            conn, snap, _remote, policy=standing_cash, origin=woo_origin, cutoff_iso=cfg['cutoff_iso'],
                            deliver=deliver, reconcile=reconcile))
                except (NotificationBlocked, KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
                    dispatched.append(dict(order_id=snap['order_id'], review=type(exc).__name__))
                if records is None or snap['payment_mode'] != 'zero_balance':
                    continue
                try:
                    dispatched.append(complete(conn, records, snap, _remote, policy=zero_balance, origin=woo_origin,
                                               cutoff_iso=cfg['cutoff_iso'], deliver=deliver, reconcile=reconcile))
                except (KeyError, TypeError, ValueError, OSError, RuntimeError, psycopg.Error) as exc:
                    dispatched.append(dict(order_id=snap['order_id'], completion='review', reason=type(exc).__name__))
        # Keep names, payment digests and package tracking out of service journals.
        summary = [{k: v for k, v in result.items() if k in ('order_id', 'review', 'status', 'milestone', 'email_sent', 'email_withheld', 'completion', 'reason')} for result in dispatched]
        print(json.dumps({'ok': True, 'enabled': True, 'transport': 'woocommerce_native', 'dispatched': summary}, default=str))
    finally:
        conn.close()
        lock.close()


if __name__ == '__main__':
    # Run the importable module, so zero_balance_completion shares its exception classes.
    from shipment_notifications import _main as run
    run()
