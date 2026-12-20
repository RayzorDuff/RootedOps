#!/usr/bin/env python3
"""Operator CLI for dynamic catalog cohort bootstrap and coordinated draft product creation.

Defaults to --dry-run (no mutations). Pass --apply explicitly to execute mutations
against MushroomProcess, ERPNext, and WooCommerce.
"""
import argparse
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from urllib.parse import quote, urlencode

ROOT = Path(__file__).resolve().parents[1]
COMMERCE_DIR = ROOT / 'integrations' / 'commerce'
SCRIPTS_DIR = Path(__file__).resolve().parent
for _path in (str(COMMERCE_DIR), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from catalog_mapping import (  # noqa: E402
    LEGACY_COHORT_IDS,
    bootstrap_existing_cohort,
    execute_new_product_request,
    validate_cohort_rows,
)
from commerce_catalog_tax import origin, request as https_request  # noqa: E402
from private_config import read_private_json  # noqa: E402
from production_order import connector  # noqa: E402


class ErpCatalogClient:
    """Minimal authenticated HTTPS client for ERPNext catalog_mapping methods."""

    def __init__(self, base_origin, authorization, *, requester=https_request):
        self.base = origin(base_origin)
        if not isinstance(authorization, str) or not authorization.strip():
            raise ValueError('ERP authorization required')
        self.authorization = authorization
        self._requester = requester

    def request(self, url, auth, method, body):
        if not url.startswith(self.base + '/'):
            raise ValueError('ERP request URL must match enrolled origin')
        path = url[len(self.base):]
        return self._requester(self.base, auth, path, method=method, body=body)


class WooDraftClient:
    """Minimal authenticated HTTPS Woo REST client for idempotent non-sellable draft creation."""

    def __init__(self, base_origin, authorization, *, requester=https_request):
        self.base = origin(base_origin)
        if not isinstance(authorization, str) or not authorization.strip():
            raise ValueError('Woo authorization required')
        self.authorization = authorization
        self._requester = requester

    def find_by_source_or_sku(self, *, source_key, sku, parent_woo_id=None):
        query = urlencode({'sku': sku, 'context': 'edit', 'per_page': '100'})
        if parent_woo_id:
            parent_seg = quote(str(parent_woo_id), safe='')
            path = f'/wp-json/wc/v3/products/{parent_seg}/variations?{query}'
        else:
            path = f'/wp-json/wc/v3/products?{query}'
        rows = self._requester(self.base, self.authorization, path, method='GET')
        if not isinstance(rows, list):
            raise ValueError('Unexpected Woo product lookup response')
        for row in rows:
            if not isinstance(row, dict):
                continue
            meta = {
                entry.get('key'): entry.get('value')
                for entry in (row.get('meta_data') or [])
                if isinstance(entry, dict)
            }
            if meta.get('_rootedops_source_key') == source_key or row.get('sku') == sku:
                return row
        return None

    def create_simple_draft(self, draft_body):
        if not isinstance(draft_body, dict) or draft_body.get('status') != 'draft':
            raise ValueError('Simple product creation must remain non-sellable draft')
        return self._requester(
            self.base,
            self.authorization,
            '/wp-json/wc/v3/products',
            method='POST',
            body=draft_body,
        )

    def create_variation_draft(self, parent_woo_id, draft_body):
        if not isinstance(draft_body, dict) or draft_body.get('status') != 'draft':
            raise ValueError('Variation creation must remain non-sellable draft')
        parent_seg = quote(str(parent_woo_id), safe='')
        return self._requester(
            self.base,
            self.authorization,
            f'/wp-json/wc/v3/products/{parent_seg}/variations',
            method='POST',
            body=draft_body,
        )


def validate_new_product_request(req):
    """Validate a create_new_product request structure and return a non-mutating preview."""
    if not isinstance(req, dict):
        raise ValueError('New product request must be a JSON object')
    request_id = str(req.get('request_id') or '').strip()
    idem_key = str(req.get('idempotency_key') or '').strip()
    payload = req.get('payload')
    if not request_id or not idem_key or not isinstance(payload, dict):
        raise ValueError('request_id, idempotency_key, and payload are required')

    sku = (payload.get('sku') or '').strip()
    title = (payload.get('public_title') or '').strip()
    erp_item_code = (payload.get('erp_item_code') or sku).strip()
    product_type = payload.get('product_type') or 'simple'
    parent_woo_id = str(payload['parent_woo_id']).strip() if payload.get('parent_woo_id') else None
    tax_hint = payload.get('tax_class') or 'pending_erp_review'

    try:
        price = Decimal(str(payload['price']))
        if not price.is_finite() or price <= 0 or price != price.quantize(Decimal('0.01')):
            raise ValueError
    except (KeyError, TypeError, InvalidOperation, ValueError) as exc:
        raise ValueError('Explicit positive reviewed price required') from exc

    if not all((sku, title, erp_item_code, payload.get('uom'), payload.get('category'), payload.get('currency'))):
        raise ValueError('Incomplete reviewed product creation payload')
    if product_type not in ('simple', 'variation'):
        raise ValueError('product_type must be simple or variation')
    if product_type == 'variation' and not parent_woo_id:
        raise ValueError('parent_woo_id required for variation draft')

    return {
        'request_id': request_id,
        'idempotency_key': idem_key,
        'ecommerce_id': req.get('ecommerce_id'),
        'provider': req.get('provider', 'woocommerce'),
        'site_key': req.get('site_key', 'danks.store'),
        'sku': sku,
        'erp_item_code': erp_item_code,
        'public_title': title,
        'price': format(price, '.2f'),
        'currency': payload['currency'],
        'product_type': product_type,
        'parent_woo_id': parent_woo_id,
        'tax_class': tax_hint,
        'source_key': (payload.get('source_key') or f'rootedops:catalog:{idem_key}').strip(),
    }


def _resolve_mp(mp, *, dsn=None, mp_database=None, env=None):
    if mp is not None:
        return mp
    source = os.environ if env is None else env
    effective_dsn = (
        dsn
        or source.get('MP_CATALOG_WORKER_DSN', '').strip()
        or source.get('COMMERCE_LIVE_MP_DSN', '').strip()
    )
    if not effective_dsn:
        raise ValueError('MP_CATALOG_WORKER_DSN or COMMERCE_LIVE_MP_DSN required for --apply')
    if mp_database:
        return SimpleNamespace(connect=connector(effective_dsn, mp_database))
    import psycopg

    return SimpleNamespace(
        connect=lambda: psycopg.connect(
            effective_dsn, connect_timeout=5, options='-c statement_timeout=15000'
        )
    )


def run_bootstrap_cohort(
    config,
    *,
    actor,
    reason='Bootstrap existing 24-product reviewed cohort',
    site=None,
    provider='woocommerce',
    apply=False,
    mp=None,
    dsn=None,
    env=None,
):
    if not isinstance(actor, str) or not actor.strip():
        raise ValueError('Explicit operator --actor required')
    published = config.get('published_inventory') or []
    if len(published) != 24 or {m['ecommerce_id'] for m in published} != set(LEGACY_COHORT_IDS):
        raise ValueError('Exact existing 24-product cohort required for bootstrap')
    validate_cohort_rows(published, require_nonempty=True, min_count=24)
    effective_site = site or config.get('site_key', 'danks.store')
    plan = {
        'mode': 'dry_run',
        'action': 'bootstrap_cohort',
        'provider': provider,
        'site_key': effective_site,
        'actor': actor.strip(),
        'reason': reason,
        'count': len(published),
        'ecommerce_ids': sorted(int(row['ecommerce_id']) for row in published),
        'ready': True,
    }
    if not apply:
        return plan
    mp_handle = _resolve_mp(mp, dsn=dsn, mp_database=config.get('mp_database'), env=env)
    result = bootstrap_existing_cohort(
        mp_handle,
        config,
        actor=actor.strip(),
        reason=reason,
        site=effective_site,
        provider=provider,
    )
    return {
        'mode': 'applied',
        'action': 'bootstrap_cohort',
        'provider': provider,
        'site_key': effective_site,
        'actor': actor.strip(),
        'result': result,
    }


def run_new_product(
    req,
    *,
    actor='catalog-worker',
    price_list='Standard Selling',
    apply=False,
    mp=None,
    erp=None,
    woo=None,
    connection=None,
    dsn=None,
    env=None,
):
    preview = validate_new_product_request(req)
    if not apply:
        return {
            'mode': 'dry_run',
            'action': 'create_new_product',
            'actor': actor,
            'price_list': price_list,
            'ready': True,
            'request': preview,
        }
    conn = connection or {}
    source = os.environ if env is None else env
    mp_handle = _resolve_mp(
        mp,
        dsn=dsn or conn.get('mp_dsn'),
        mp_database=conn.get('mp_database'),
        env=source,
    )
    if erp is None:
        erp_origin = conn.get('erp_origin') or source.get('ERP_ORIGIN', '').strip()
        erp_auth = conn.get('erp_authorization') or source.get('ERP_AUTHORIZATION', '').strip()
        erp = ErpCatalogClient(erp_origin, erp_auth)
    if woo is None:
        woo_origin = conn.get('woo_origin') or source.get('WOO_ORIGIN', '').strip()
        woo_auth = conn.get('woo_authorization') or source.get('WOO_AUTHORIZATION', '').strip()
        woo = WooDraftClient(woo_origin, woo_auth)
    result = execute_new_product_request(
        mp_handle,
        erp,
        woo,
        req,
        actor=actor,
        price_list=price_list,
    )
    return {
        'mode': 'applied',
        'action': 'create_new_product',
        'actor': actor,
        'result': result,
    }


def _add_mode_flags(subparser):
    group = subparser.add_mutually_exclusive_group()
    group.add_argument(
        '--dry-run',
        action='store_true',
        default=False,
        help='Validate and print planned action without mutating remote state (default).',
    )
    group.add_argument(
        '--apply',
        action='store_true',
        default=False,
        help='Explicitly apply the validated catalog operation.',
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)

    p_boot = sub.add_parser(
        'bootstrap-cohort',
        help='Idempotently bootstrap the reviewed 24-product cohort (62..85) into MP.',
    )
    p_boot.add_argument('--config', required=True, type=Path)
    p_boot.add_argument('--actor', required=True)
    p_boot.add_argument('--reason', default='Bootstrap existing 24-product reviewed cohort')
    p_boot.add_argument('--site')
    p_boot.add_argument('--provider', default='woocommerce')
    _add_mode_flags(p_boot)

    p_new = sub.add_parser(
        'new-product',
        help='Execute one claimed create_new_product request (ERP-first + Woo non-sellable draft).',
    )
    p_new.add_argument('--request', required=True, type=Path)
    p_new.add_argument('--connection', type=Path)
    p_new.add_argument('--actor', default='catalog-worker')
    p_new.add_argument('--price-list', default='Standard Selling')
    _add_mode_flags(p_new)

    args = parser.parse_args(argv)
    try:
        if args.command == 'bootstrap-cohort':
            config = read_private_json(args.config, expected_credential_names={'commerce-order.json'})
            output = run_bootstrap_cohort(
                config,
                actor=args.actor,
                reason=args.reason,
                site=args.site,
                provider=args.provider,
                apply=args.apply,
            )
        else:
            req = read_private_json(args.request)
            conn = read_private_json(args.connection) if args.connection else None
            output = run_new_product(
                req,
                actor=args.actor,
                price_list=args.price_list,
                apply=args.apply,
                connection=conn,
            )
    except ValueError as exc:
        sys.stderr.write(f'Catalog bootstrap validation error: {exc}\n')
        return 1
    except Exception:
        sys.stderr.write('Catalog bootstrap operation failed\n')
        return 1
    sys.stdout.write(json.dumps(output, indent=2, sort_keys=True) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
