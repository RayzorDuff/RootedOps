"""Verify Woo's already calculated totals before payment using reviewed tax policy."""
import argparse
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4
from wsgiref.simple_server import WSGIRequestHandler, make_server

import checkout_catalog
from checkout_co_gis import cart_rates, determine, dynamic_enabled, extract_rate_bindings, scope, with_item_reviews
from co_admin_metadata import (
    AdminMetadataCache,
    CACHE_ENV as CO_ADMIN_METADATA_ENV,
    DEFAULT_CACHE_PATH as CO_ADMIN_METADATA_DEFAULT_PATH,
    DEFAULT_MAX_AGE_DAYS,
)
from co_ttr import DATASET as CO_TTR_DATASET, PROVIDER as CO_TTR_PROVIDER, TOKEN_ENV as CO_TTR_TOKEN, ColoradoGIS
from destination_jurisdiction import FIELDS, METADATA_KEY, RefuseRedirect, address_identity, attest, broker_lookup, policy_digest
from draft_mapping import cents
from orders import OrderReview, normalize_order, woo_source

META = 'rootedops_checkout_tax_v1'
KEY_ENV = 'COMMERCE_CHECKOUT_TAX_EVIDENCE_KEY'
MAX_VALIDITY = 300
STAMP = '%Y-%m-%dT%H:%M:%S'
TOTALS = ('total', 'total_tax', 'cart_tax', 'shipping_tax', 'shipping_total', 'discount_total', 'discount_tax')
TRANSIENT = frozenset({
    'destination_jurisdiction_review', 'tax_rate_review', 'tax_policy_expired_review',
    'tax_delivery_fee_review', 'channel_tax_configuration_review', 'tax_evidence_unavailable',
    'colorado_gis_review', 'catalog_identity_unavailable',
})
TRANSIENT_COLLECTION_REASONS = frozenset({
    'administration_metadata_unavailable', 'administration_metadata_stale', 'administration_metadata_expired',
})
RECONCILE_TRIGGER_REASONS = frozenset({
    'municipality_administration_unmatched',
    'administration_metadata_unavailable',
    'administration_metadata_stale',
    'administration_metadata_expired',
})
DEFAULT_RECONCILE_COOLDOWN_SECONDS = 900
LOG = logging.getLogger('rootedops.checkout_tax')


class MetadataReconcileTrigger:
    """Bounded, cooldown-protected, non-blocking trigger to the authenticated local tax-metadata endpoint.

    Ensures an unmatched municipality or stale metadata cache automatically kicks off authoritative
    CDOR reconciliation without ever blocking checkout indefinitely or hammering upstream CDOR.
    """

    def __init__(self, endpoint_url: str, token: str, *, cooldown_seconds: int = DEFAULT_RECONCILE_COOLDOWN_SECONDS,
                 opener=None, clock=time.monotonic, background: bool = True):
        self._url = endpoint_url.rstrip('/') + '/v1/run'
        self._token = token.strip()
        self._cooldown = max(1, int(cooldown_seconds))
        self._opener = opener or build_opener(ProxyHandler({}), RefuseRedirect)
        self._clock = clock
        self._background = background
        self._lock = threading.Lock()
        self._last_trigger = None
        self._in_flight = False

    def trigger(self, reason: str, correlation: str) -> bool:
        with self._lock:
            now = self._clock()
            if self._in_flight:
                return False
            if self._last_trigger is not None and (now - self._last_trigger) < self._cooldown:
                return False
            self._last_trigger = now
            self._in_flight = True

        def _dispatch():
            try:
                body = json.dumps({
                    'reason': 'reconcile_unmatched',
                    'force': True,
                    'interval_seconds': 21600,
                    'max_age_hours': 20,
                }).encode()
                req = Request(
                    self._url,
                    data=body,
                    headers={
                        'Authorization': 'Bearer ' + self._token,
                        'Content-Type': 'application/json',
                        'X-Correlation-Id': f'checkout-{correlation[:48]}',
                    },
                    method='POST',
                )
                with self._opener.open(req, timeout=10) as resp:
                    resp.read(4096)
            except Exception:
                LOG.warning('tax_metadata_reconcile_trigger_failed reason=%s correlation=%s', reason, correlation)
            finally:
                with self._lock:
                    self._in_flight = False

        if self._background:
            thread = threading.Thread(target=_dispatch, name='co-tax-meta-reconcile', daemon=True)
            thread.start()
        else:
            _dispatch()
        return True


class PrivateRequestHandler(WSGIRequestHandler):
    def log_message(self, format, *args):
        # Standard WSGI access logs include the caller's raw request target.
        pass


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def signature(proof, secret):
    if not isinstance(secret, str) or len(secret) < 32:
        raise ValueError('Checkout signing key unavailable')
    return hmac.digest(secret.encode(), encode(proof), 'sha256').hex()


def tax_basis(quote):
    excluded = {'quote_id', 'prepayment', 'revision', 'source_event',
                'payment_reference', 'paid_at_gmt', 'promotion_digest'}
    return {key: value for key, value in quote.items() if key not in excluded}


def allocations(row):
    result = []
    for part in row['taxes']:
        amount = Decimal(str(part['total']))
        if (not amount.is_finite() or not 0 <= amount <= 10_000_000
                or amount != amount.quantize(Decimal('0.00000001'))):
            raise ValueError('Bounded positive or zero Woo tax allocation required')
        result.append((str(part['id']), format(amount.normalize(), 'f')))
    return sorted(result)


def snapshot(order):
    """Canonicalize the native checkout fields available again in the webhook."""
    if order.get('fee_lines') != []:
        raise OrderReview('tax_delivery_fee_review')
    destination = {field: order['shipping'].get(field) or '' for field in FIELDS}
    lines = sorted((row['id'], row['product_id'], row['variation_id'], row['sku'], row['quantity'],
                    str(cents(row['subtotal'])), str(cents(row['total'])), str(cents(row['total_tax'])),
                    allocations(row)) for row in order['line_items'])
    shipping = sorted((row['id'], row['method_id'], str(row['instance_id']), str(cents(row['total'])),
                       str(cents(row['total_tax'])), allocations(row)) for row in order['shipping_lines'])
    discounts = sorted((row['code'], str(cents(row['discount'])), str(cents(row['discount_tax'])))
                       for row in order['coupon_lines'])
    rates = sorted((str(row['rate_id']), str(cents(row['tax_total'])), str(cents(row['shipping_tax_total'])))
                   for row in order['tax_lines'])
    return dict(order_id=order['id'], created=order['date_created_gmt'], destination=destination,
                currency=order['currency'], prices_include_tax=order['prices_include_tax'],
                totals={field: str(cents(order[field])) for field in TOTALS},
                lines=lines, shipping=shipping, coupons=discounts, rates=rates, fees=[])


def timestamp(value):
    return int(datetime.strptime(value, STAMP).replace(tzinfo=timezone.utc).timestamp())


def optional_resolution(order, policy, resolver):
    from channel_tax import ordinary_domestic, zero_consideration

    if resolver is None or any(row['key'] == METADATA_KEY for row in order.get('meta_data', [])):
        return None
    if order['shipping_lines'][0]['method_id'] in ('local_pickup', 'pickup_location'):
        return None
    address, address_ref = address_identity(order['shipping'])
    if address_ref in policy.get('destinations', {}) or (
            ordinary_domestic(address) and (
                address['state'] in policy.get('no_collection', {})
                or address['state'] in policy.get('zero_consideration', {}) and zero_consideration(order))):
        return None
    try:
        result = attest(order['shipping'], order['date_created_gmt'][:10], policy, resolver,
                        os.environ.get('COMMERCE_JURISDICTION_EVIDENCE_KEY'))
    except (OSError, ArithmeticError, AttributeError, KeyError, TypeError, ValueError) as error:
        raise OrderReview('destination_jurisdiction_review') from error
    return encode(result).decode()


def issue(raw, config, secret, now, *, resolver=None, calculator=None, catalog=None, admin_metadata=None):
    from channel_tax import woo_evidence, zero_consideration

    policy = config['channel_tax_policy']
    order, identity = woo_source(raw, policy['site_key'], 'prepayment')
    # Cash is paid later. The verification then covers the order itself and never a payment.
    cash = order.get('tender') == 'cash'
    eligible = ('pending', 'failed', 'checkout-draft') + (
        ('processing',) if cash and order.get('created_via') == 'admin' else ())
    if order.get('tender') not in (None, 'cash') or order.get('status') not in eligible or order.get('date_paid_gmt'):
        raise ValueError('Checkout is not eligible for verification')
    if cash and cents(order['total']) <= 0:
        raise ValueError('A cash order needs an amount to pay')
    nonce = order['checkout_nonce']
    if not re.fullmatch(r'[0-9a-f]{32}', nonce):
        raise ValueError('Checkout nonce required')
    created = timestamp(order['date_created_gmt'])
    if (now < created or now // 86400 != created // 86400
            or policy['version'] != 2 or policy.get('prepayment_required') is not True
            or policy.get('gift_only') is True):
        raise OrderReview('tax_policy_expired_review')
    facts = snapshot(order)
    mappings, item_tax = checkout_catalog.resolve(
        config, [row['variation_id'] or row['product_id'] for row in order['line_items']], catalog,
        order['date_created_gmt'][:10])
    # Use the same mapping and commercial validation as the webhook. Tender
    # evidence is supplied later by the genuine paid Woo snapshot and Clover.
    candidate = dict(order, status='pending', payment_method='', transaction_id='', refunds=[])
    event = normalize_order(candidate, identity, mappings, {'': 'manual_unpaid'},
                            reviewed_mapping=True, inventory_required=False,
                            pilot_items={m['erp_item_code'] for m in mappings.values()})
    dynamic = resolved = co_gis_rate_ids = co_gis_admin = None
    if len(order['shipping_lines']) == 1:
        shipping = order['shipping_lines'][0]
        method = f"{shipping['method_id']}:{shipping['instance_id']}"
        if method.startswith('pickup_location:') or policy.get('co_gis'):
            address, reference, pickup = scope(policy, order['shipping'], method, order.get('pickup_origin'))
        if policy.get('co_gis'):
            if (address['country'], address['state']) == ('US', 'CO') and (
                    pickup.get('co_gis') is True if pickup else
                    not (zero_consideration(order) and 'CO' in policy.get('zero_consideration', {}))):
                items = {row['line_id']: row['erp_item_code'] for row in event['lines']}
                required = {items[str(row['id'])] for row in order['line_items'] if cents(row['total'])}
                classified = with_item_reviews(policy, item_tax)
                day = order['date_created_gmt'][:10]
                paid_freight = bool(cents(shipping['total']))
                dynamic, rule = determine(classified, address, reference, day, method,
                                          required, paid_freight, calculator, admin_metadata=admin_metadata)
                co_gis_admin = rule.get('admin_evidence')
                if dynamic_enabled(classified):
                    try:
                        co_gis_rate_ids = extract_rate_bindings(
                            classified, dynamic, reference, day, method,
                            required, paid_freight, order['tax_lines'],
                            admin_evidence=co_gis_admin,
                        )
                    except (ArithmeticError, KeyError, TypeError, ValueError) as error:
                        raise OrderReview('tax_rate_review', reason=getattr(error, 'reason', None) or 'gis_rate_id_unreviewed') from error
        if dynamic is None:
            resolved = optional_resolution(order, policy, resolver)
    if resolved:
        order = dict(order, meta_data=[*order.get('meta_data', []), dict(key=METADATA_KEY, value=resolved)])
    tax = woo_evidence(order, event, policy, issuing=True, dynamic=dynamic, item_tax=item_tax,
                       co_gis_rate_ids=co_gis_rate_ids, co_gis_admin=co_gis_admin)
    expires_at = min(now + MAX_VALIDITY, (now // 86400 + 1) * 86400 - 1)
    proof = dict(version=2 if cash else 1, site_key=policy['site_key'], merchant_id=policy['merchant_id'],
                 order_id=order['id'],
                 policy_sha256=policy_digest(policy), nonce=nonce, issued_at=now, expires_at=expires_at,
                 snapshot_sha256=digest(facts), determination_sha256=digest(tax_basis(tax)))
    if cash:
        proof['tender'] = 'cash'
    result = {'proof': proof, 'signature': signature(proof, secret)}
    if resolved:
        result['jurisdiction'] = resolved
    if dynamic is not None:
        result['co_gis'] = dynamic
    if co_gis_rate_ids:
        result['co_gis_rate_ids'] = co_gis_rate_ids
    if co_gis_admin is not None:
        result['co_gis_admin'] = co_gis_admin
    if item_tax:
        result['item_tax'] = item_tax
    return result


def recorded_co_gis_rate_ids(order):
    """Dynamic Woo rate bindings stored with the checkout proof. ``verify_order_proof`` authenticates them."""
    try:
        raw, = [row['value'] for row in order.get('meta_data', []) if row['key'] == META]
        return json.loads(raw).get('co_gis_rate_ids')
    except (AttributeError, TypeError, ValueError):
        return None


def recorded_item_tax(order):
    """Classifications stored with the checkout proof. ``verify_order_proof`` authenticates them."""
    try:
        raw, = [row['value'] for row in order.get('meta_data', []) if row['key'] == META]
        return json.loads(raw).get('item_tax')
    except (AttributeError, TypeError, ValueError):
        return None


def proof_time_matches(order, proof):
    """Card orders must be paid while the proof is valid. Cash orders carry their own proof and no payment."""
    created = timestamp(order['date_created_gmt'])
    if order.get('payment_method') == 'cod':
        return (proof['version'] == 2 and proof.get('tender') == 'cash' and not order.get('transaction_id')
                and created <= proof['issued_at'] and proof['issued_at'] // 86400 == created // 86400)
    paid = timestamp(order['date_paid_gmt'])
    return (proof['version'] == 1 and 'tender' not in proof
            and created <= proof['issued_at'] <= paid <= proof['expires_at'] and paid // 86400 == created // 86400)


def verify_order_proof(order, quote):
    try:
        raw, = [row['value'] for row in order.get('meta_data', []) if row['key'] == META]
        envelope = json.loads(raw)
        proof = envelope['proof']
        if (not hmac.compare_digest(envelope['signature'], signature(proof, os.environ.get(KEY_ENV)))
                or proof['site_key'] != quote['site_key']
                or proof['merchant_id'] != quote['merchant_id']
                or proof['order_id'] != order['id'] or proof['policy_sha256'] != quote['policy_sha256']
                or not proof_time_matches(order, proof)
                or not 0 <= proof['expires_at'] - proof['issued_at'] <= MAX_VALIDITY
                or proof['snapshot_sha256'] != digest(snapshot(order))
                or proof['determination_sha256'] != digest(tax_basis(quote))):
            raise ValueError('Checkout verification differs from the paid snapshot')
        return envelope
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError) as error:
        raise OrderReview('tax_evidence_unavailable') from error


def policy_for_paid_order(order, current, retained):
    """Choose an explicitly retained policy using the authenticated checkout digest."""
    if not retained or current.get('prepayment_required') is not True:
        return current
    try:
        raw, = [row['value'] for row in order.get('meta_data', []) if row['key'] == META]
        envelope = json.loads(raw)
        proof = envelope['proof']
        if not hmac.compare_digest(envelope['signature'], signature(proof, os.environ.get(KEY_ENV))):
            raise ValueError('Unauthenticated checkout policy')
        key = proof['policy_sha256']
        if key == policy_digest(current):
            return current
        previous = retained[key]
        if (policy_digest(previous) != key or previous.get('prepayment_required') is not True
                or previous['site_key'] != current['site_key'] or previous['merchant_id'] != current['merchant_id']
                or previous.get('gift_only') != current.get('gift_only')):
            raise ValueError('Retained policy conflicts with current checkout scope')
        return previous
    except (KeyError, TypeError, ValueError) as error:
        raise OrderReview('tax_evidence_unavailable') from error


def _admin_metadata_health(policy, admin_metadata, day):
    if not dynamic_enabled(policy):
        return None
    dyn = policy['co_gis']['dynamic_jurisdictions']
    meta_cfg = dyn.get('administration_metadata')
    if meta_cfg is None:
        reg = dyn.get('administration_registry') or {}
        return {
            'status': 'inline_policy',
            'valid_from': reg.get('valid_from'),
            'valid_through': reg.get('valid_through'),
        }
    mode = meta_cfg.get('mode', 'upstream_or_cache')
    if mode == 'upstream_only':
        return {'status': 'upstream_only'}
    max_age = meta_cfg.get('max_cache_age_days', DEFAULT_MAX_AGE_DAYS)
    if admin_metadata is None:
        return {'status': 'missing', 'path_configured': False, 'max_age_days': max_age}
    if hasattr(admin_metadata, 'health_status'):
        return admin_metadata.health_status(day, max_age_days=max_age)
    return {'status': 'configured', 'max_age_days': max_age}


def application(config, token, secret, *, resolver=None, calculator=None, catalog=None,
                admin_metadata=None, reconcile_trigger=None,
                clock=lambda: int(datetime.now(timezone.utc).timestamp())):
    policy = config['channel_tax_policy']
    if (not re.fullmatch(r'[A-Za-z0-9_-]{43,128}', token)
            or token == secret or not isinstance(secret, str) or len(secret) < 32
            or policy.get('enabled') is not True or policy.get('prepayment_required') is not True
            or policy.get('version') != 2 or not policy.get('site_key') or not policy.get('policy_id')
            or not policy.get('merchant_id')
            or not (catalog or config.get('mappings'))):
        raise ValueError('Private checkout verification configuration required')

    def handle(environ, respond):
        method, path = environ.get('REQUEST_METHOD'), environ.get('PATH_INFO')
        correlation = uuid4().hex
        status, body = '404 Not Found', {'error': 'not_found'}
        if hmac.compare_digest(environ.get('HTTP_AUTHORIZATION', '').encode(), ('Bearer ' + token).encode()):
            now = clock()
            if (method, path) == ('GET', '/health'):
                day = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
                active = policy['valid_from'] <= day <= (day if policy['valid_through'] is None else policy['valid_through'])
                status = '200 OK' if active else '503 Service Unavailable'
                body = dict(policy_sha256=policy_digest(policy), policy_current=active,
                            catalog_source='erpnext' if catalog else 'installed_list',
                            mapped_products=len(config.get('mappings') or {}),
                            colorado_dynamic=calculator is not None,
                            colorado_dynamic_jurisdictions=dynamic_enabled(policy),
                            colorado_reviewed_item_classes=len(policy.get('co_gis', {}).get('item_classifications', {})),
                            colorado_reviewed_authorities=len(policy.get('co_gis', {}).get('authorities', {})),
                            resolver_path=(policy.get('address_resolution', {}).get('provider', 'configured')
                                           if resolver is not None else 'woo_or_reviewed_policy'))
                meta_health = _admin_metadata_health(policy, admin_metadata, day)
                if meta_health is not None:
                    body['colorado_admin_metadata'] = meta_health
                if config.get('catalog_job'):
                    body.update(catalog_job=config['catalog_job'], catalog_active=config['mappings'])
            elif method == 'POST' and path in ('/verify', '/calculate'):
                try:
                    size = int(environ.get('CONTENT_LENGTH', ''))
                    if not 0 < size <= 262144:
                        raise ValueError('Bounded checkout request required')
                    raw = environ['wsgi.input'].read(size)
                    if path == '/calculate':
                        if not policy.get('co_gis'):
                            raise ValueError('Dynamic tax is disabled')
                        day = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
                        body = dict(rates=cart_rates(json.loads(raw), config, day, calculator, catalog,
                                                     admin_metadata=admin_metadata),
                                    policy_sha256=policy_digest(policy))
                    else:
                        body = issue(raw, config, secret, now, resolver=resolver, calculator=calculator,
                                     catalog=catalog, admin_metadata=admin_metadata)
                    status = '200 OK'
                except OrderReview as error:
                    is_transient = (
                        error.code in TRANSIENT
                        or (error.code == 'tax_collection_scope_review' and error.reason in TRANSIENT_COLLECTION_REASONS)
                    )
                    status = '503 Service Unavailable' if is_transient else '422 Unprocessable Entity'
                    body = {'error': error.code, 'correlation': correlation}
                    if error.reason:
                        body['reason'] = error.reason
                    if error.details:
                        for safe_key in ('administration_route', 'tax_calculated'):
                            if safe_key in error.details:
                                body[safe_key] = error.details[safe_key]
                    if (reconcile_trigger is not None
                            and error.code == 'tax_collection_scope_review'
                            and error.reason in RECONCILE_TRIGGER_REASONS):
                        triggered = (reconcile_trigger.trigger(error.reason, correlation)
                                     if hasattr(reconcile_trigger, 'trigger')
                                     else bool(reconcile_trigger(error.reason, correlation)))
                        if triggered:
                            body['reconciliation_triggered'] = True
                except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
                    status, body = '422 Unprocessable Entity', {'error': 'checkout_review', 'correlation': correlation}
                if 'error' in body:
                    LOG.warning('checkout_tax result=%s reason=%s correlation=%s',
                                body['error'], body.get('reason', 'none'), correlation)
        data = encode(body)
        respond(status, [('Content-Type', 'application/json'), ('Cache-Control', 'no-store'),
                         ('Content-Length', str(len(data)))])
        return [data]

    return handle


def configured_resolver(settings, environment):
    broker = settings.get('resolver_broker_url')
    use_co_ttr = settings.get('co_ttr_resolver', False)
    if type(use_co_ttr) is not bool or (broker and use_co_ttr):
        raise ValueError('Select one checkout resolver')
    if use_co_ttr:
        policy = settings['channel_tax_policy']['address_resolution']
        if (policy.get('enabled') is not True or policy.get('provider') != CO_TTR_PROVIDER
                or CO_TTR_DATASET not in policy.get('datasets', [])
                or len(environment.get('COMMERCE_JURISDICTION_EVIDENCE_KEY', '')) < 32):
            raise ValueError('A reviewed Colorado GIS resolution policy and signing key are required')
        return ColoradoGIS(environment.get(CO_TTR_TOKEN)).lookup
    return broker_lookup(broker, environment.get('COMMERCE_CHECKOUT_RESOLVER_TOKEN')) if broker else None


def checkout_runtime(credential, environment):
    """Read the participant's generated policy after an atomic catalog publication."""
    from private_config import read_private_json

    base = read_private_json(credential, expected_credential_names={'checkout-tax.json'})
    generated = environment.get('COMMERCE_CHECKOUT_CATALOG_RUNTIME')
    if not generated:
        return base
    path = Path(generated)
    if not path.is_absolute():
        raise ValueError('Catalog checkout runtime must use an absolute path')
    current = read_private_json(path)
    for field in ('site_key', 'merchant_id'):
        if current['channel_tax_policy'][field] != base['channel_tax_policy'][field]:
            raise ValueError('Catalog checkout runtime differs from the enrolled store')
    return current


def configured_admin_metadata(settings, environment):
    """Resolve the read-only CDOR administration metadata cache loader and optional reconcile trigger."""
    policy = settings.get('channel_tax_policy') or {}
    cache_path = (environment.get(CO_ADMIN_METADATA_ENV) or '').strip()
    if not cache_path and dynamic_enabled(policy):
        meta_cfg = (policy.get('co_gis') or {}).get('dynamic_jurisdictions', {}).get('administration_metadata')
        if isinstance(meta_cfg, dict) and meta_cfg.get('mode', 'upstream_or_cache') == 'upstream_or_cache':
            cache_path = str(CO_ADMIN_METADATA_DEFAULT_PATH)
    admin_metadata = AdminMetadataCache(cache_path) if cache_path else None
    meta_url = (environment.get('COMMERCE_TAX_METADATA_URL') or '').strip()
    meta_token = (environment.get('COMMERCE_TAX_METADATA_TOKEN') or '').strip()
    reconcile_trigger = (
        MetadataReconcileTrigger(meta_url, meta_token)
        if meta_url and len(meta_token) >= 43 else None
    )
    return admin_metadata, reconcile_trigger


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--port', type=int, default=8104)
    args = parser.parse_args()
    try:
        settings = checkout_runtime(args.config, os.environ)
    except (OSError, ValueError, KeyError, TypeError):
        parser.error('Private checkout configuration file required')
    try:
        resolver = configured_resolver(settings, os.environ)
        catalog = checkout_catalog.configured(settings, os.environ)
        calculator = (ColoradoGIS(os.environ.get(CO_TTR_TOKEN)).determine
                      if settings['channel_tax_policy'].get('co_gis') else None)
        admin_metadata, reconcile_trigger = configured_admin_metadata(settings, os.environ)
    except (KeyError, TypeError, ValueError):
        parser.error('Invalid private checkout jurisdiction resolver configuration')

    def service(environ, respond):
        # Bind each request to one complete policy generation. Never fall back
        # to cached mappings after a failed reload or an empty active cohort.
        try:
            current = checkout_runtime(args.config, os.environ)
            current_service = application(current, os.environ['COMMERCE_CHECKOUT_TAX_TOKEN'], os.environ[KEY_ENV],
                                          resolver=resolver, calculator=calculator, catalog=catalog,
                                          admin_metadata=admin_metadata, reconcile_trigger=reconcile_trigger)
        except (OSError, KeyError, ValueError, TypeError):
            respond('503 Service Unavailable', [('Content-Type', 'application/json')])
            return [b'{"error":"checkout_unavailable"}']
        return current_service(environ, respond)

    with make_server('127.0.0.1', args.port, service, handler_class=PrivateRequestHandler) as server:
        server.serve_forever()
