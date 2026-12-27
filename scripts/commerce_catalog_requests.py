#!/usr/bin/env python3
"""Process reviewed MushroomProcess catalog requests (MP migrations 096 and 098).

Operators queue requests in Inventory & Commerce Mapping: Request New Products
(create ERPNext and WooCommerce drafts), Request Link Verification (verify
existing products), Request Publication (publish a reviewed draft) or Check
Editorial Content (read-only comparison). Each run:

  1. returns claims left by an interrupted run to reconcile-only processing,
  2. processes pending requests, and
  3. reconciles uncertain requests by readback (never re-creating).

New WooCommerce products are drafts with zero stock. Only a reviewed
publication request publishes a product: it writes the ERPNext title,
descriptions and SEO, status publish and the declared catalog visibility, after
checking that ERPNext content is Published and its Item Price matches Woo.
Publish & Activate (MP 105) also lets it publish draft ERPNext content that the
operator approved, when that content is unchanged. The n8n endpoint continues
those authorizations; this command only processes the requests already queued.
The worker never activates a mapping, changes stock, price, tax or images, or
edits an existing product other than writing a confirmed missing source key.

Without --confirm-live-writes it lists the work a live run would take and
keeps no change.

--refresh-item-groups instead reads ERPNext's leaf Item Groups (a read-only
GET; the ERP user needs read access to Item Group) and records them in
MushroomProcess for the product-creation dropdown. It processes no request and
writes nothing to ERPNext or WooCommerce. Run it after installation and
whenever Item Groups change; the page marks the list stale after 24 hours.

Private configuration (mode 0600 or a systemd credential named catalog.json):
  mp_dsn             libpq DSN of the restricted mp_catalog_worker login
  woo_origin         HTTPS storefront origin
  woo_authorization  WooCommerce REST Authorization header value
  erp_origin         HTTPS ERPNext origin
  erp_authorization  ERPNext API Authorization header value (Sales Manager; needs read
                     access to Item Price for publication price review)
  site_key           MushroomProcess ledger site key (for example danks.store)
"""
import argparse
import json
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.parse import quote, urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrations/commerce'))
from catalog_mapping import preview_catalog_requests, process_catalog_requests, refresh_item_groups
from private_config import read_private_json

sys.path.insert(0, str(Path(__file__).resolve().parent))
from commerce_catalog_tax import origin, request

SOURCE_META = '_rootedops_source_key'


def _numeric(value):
    text = str(value)
    if not text.isdigit() or text.startswith('0'):
        raise ValueError('Numeric Woo identity required')
    return text


class WooCatalog:
    """Minimal WooCommerce REST client for draft creation and identity readback."""

    def __init__(self, config, call=request):
        self.origin = origin(config['woo_origin'])
        self.authorization = config['woo_authorization']
        self._request = call

    def _call(self, path, method='GET', body=None):
        return self._request(self.origin, self.authorization, '/wp-json/wc/v3/products' + path,
                             method=method, body=body)

    def find_by_source_or_sku(self, *, source_key, sku, parent_woo_id=None):
        """Return the one product or variation with this exact SKU, or None.

        WooCommerce enforces unique SKUs, so the SKU locates any earlier
        attempt; the caller then verifies the source-key meta.
        """
        query = urlencode({'sku': sku, 'status': 'any', 'context': 'edit', 'per_page': 10})
        path = f'/{_numeric(parent_woo_id)}/variations?{query}' if parent_woo_id else f'?{query}'
        rows = [row for row in self._call(path) if row.get('sku') == sku]
        if len(rows) > 1:
            raise ValueError(f'WooCommerce returned {len(rows)} products with SKU {sku}')
        return rows[0] if rows else None

    def create_simple_draft(self, body):
        if body.get('status') != 'draft':
            raise ValueError('Only draft products are created')
        return self._call('', 'POST', body)

    def create_variable_draft(self, body):
        if body.get('status') != 'draft' or body.get('type') != 'variable':
            raise ValueError('Only draft variable parents are created')
        return self._call('', 'POST', body)

    def create_variation_draft(self, parent_woo_id, body):
        if body.get('status') != 'private' or body.get('backorders') != 'no' or body.get('stock_quantity') != 0:
            raise ValueError('A new variation is private, has zero stock and allows no backorders')
        return self._call(f'/{_numeric(parent_woo_id)}/variations', 'POST', body)

    def set_parent_attributes(self, product_id, attributes):
        """Add options and variation attributes of a family parent; callers pass the merged list."""
        return self._call(f'/{_numeric(product_id)}', 'PUT', {'attributes': attributes})

    def update_variation_publication(self, product_id, variation_id, body):
        """Write only the canonical variation description and status publish."""
        if not body or set(body) - {'description', 'status'} or body.get('status', 'publish') != 'publish':
            raise ValueError('Variation publication writes only the description and status publish')
        return self._call(f'/{_numeric(product_id)}/variations/{_numeric(variation_id)}', 'PUT', body)

    def get_product(self, product_id):
        return self._call(f'/{_numeric(product_id)}?context=edit')

    def get_variation(self, product_id, variation_id):
        return self._call(f'/{_numeric(product_id)}/variations/{_numeric(variation_id)}?context=edit')

    def list_categories(self):
        rows = []
        for page in range(1, 11):
            batch = self._call(f'/categories?per_page=100&page={page}&orderby=id&order=asc')
            rows += batch
            if len(batch) < 100:
                return rows
        raise ValueError('WooCommerce has more than 1,000 product categories')

    def update_publication(self, product_id, body):
        """Write only canonical content, SEO metadata, status publish and catalog visibility."""
        allowed = {'name', 'description', 'short_description', 'status', 'catalog_visibility', 'meta_data'}
        if not body or set(body) - allowed or body.get('status', 'publish') != 'publish':
            raise ValueError('Publication writes only canonical content, SEO, status publish and visibility')
        if any(m.get('key') not in ('_rootedops_seo_title', '_rootedops_seo_description')
               for m in body.get('meta_data', [])):
            raise ValueError('Publication writes only RootedOps SEO metadata')
        return self._call(f'/{_numeric(product_id)}', 'PUT', body)

    def set_catalog_visibility(self, product_id, visibility):
        """Write only catalog_visibility (reviewed MP 094 visibility request)."""
        if visibility not in ('visible', 'catalog', 'search', 'hidden'):
            raise ValueError('Unsupported catalog visibility')
        return self._call(f'/{_numeric(product_id)}', 'PUT', {'catalog_visibility': visibility})

    def set_source_key(self, product_id, source_key, variation_id=None):
        path = f'/{_numeric(product_id)}' + (f'/variations/{_numeric(variation_id)}' if variation_id else '')
        return self._call(path, 'PUT',
                          {'meta_data': [{'key': SOURCE_META, 'value': source_key}]})


class ErpCatalog:
    """ERPNext client using the reviewed rootedops_commerce endpoints."""

    def __init__(self, config, call=request):
        self.base = origin(config['erp_origin'])
        self.authorization = config['erp_authorization']
        self._request = call

    def request(self, url, authorization, method, body):
        if not url.startswith(self.base + '/'):
            raise ValueError('ERPNext request outside the configured origin')
        return self._request(self.base, authorization, url[len(self.base):], method=method, body=body)

    def _resource(self, doctype, name):
        try:
            return self._request(self.base, self.authorization,
                                 f'/api/resource/{quote(doctype)}/{quote(name, safe="")}')['data']
        except HTTPError as exc:
            if exc.code == 404:
                return None
            raise

    def get_item(self, item_code):
        return self._resource('Item', item_code)

    def get_content(self, item_code):
        return self._resource('Commercial Product Content', item_code)

    def publish_content(self, item_code, modified):
        """Set only the publication status; ERPNext refuses when the record changed after ``modified``."""
        return self._request(self.base, self.authorization,
                             f'/api/resource/Commercial%20Product%20Content/{quote(item_code, safe="")}',
                             method='PUT', body={'publication_status': 'Published', 'modified': modified})['data']

    def get_item_prices(self, item_code, price_list):
        """Selling Item Price rows for one Item on one price list (read-only)."""
        query = urlencode({
            'filters': json.dumps([['item_code', '=', item_code], ['price_list', '=', price_list],
                                   ['selling', '=', 1]]),
            'fields': json.dumps(['name', 'price_list_rate', 'currency', 'uom']),
            'limit_page_length': 10,
        })
        return self._request(self.base, self.authorization, f'/api/resource/Item%20Price?{query}')['data']

    def _classification(self, method, body=None, **query):
        path = '/api/method/rootedops_commerce.item_tax_review.' + method + ('?' + urlencode(query) if query else '')
        return self._request(self.base, self.authorization, path,
                             **({'method': 'POST', 'body': body} if body is not None else {}))['message']

    def list_tax_classifications(self):
        return self._classification('tax_classification_options')

    def get_classification(self, item_code):
        return self._classification('catalog_item_classification', item=item_code)

    def record_classification(self, **review):
        """Record the operator's choice; ERPNext checks the operator and returns any refusal."""
        return self._classification('record_catalog_classification', review)

    def list_leaf_item_groups(self, limit):
        query = urlencode({
            'filters': json.dumps([['is_group', '=', 0]]),
            'fields': json.dumps(['name', 'parent_item_group', 'is_group']),
            'order_by': 'name asc',
            'limit_page_length': int(limit),
        })
        return self._request(self.base, self.authorization, f'/api/resource/Item%20Group?{query}')['data']


class Database:
    def __init__(self, dsn):
        self.dsn = dsn

    def connect(self):
        import psycopg
        return psycopg.connect(self.dsn, connect_timeout=5, options='-c statement_timeout=15000')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--limit', type=int, default=5, choices=range(1, 26), metavar='1-25',
                        help='Most requests to process in this run (default 5)')
    parser.add_argument('--stale-minutes', type=int, default=15, choices=range(5, 1441), metavar='5-1440',
                        help='Age after which an interrupted claim is reconciled (default 15)')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--confirm-live-writes', action='store_true',
                      help='Required to claim requests and write to ERPNext and WooCommerce')
    mode.add_argument('--refresh-item-groups', action='store_true',
                      help='Read ERPNext leaf Item Groups and record them in MushroomProcess; processes no request')
    args = parser.parse_args(argv)
    config = read_private_json(args.config, expected_credential_names={'catalog.json'})
    mp = Database(config['mp_dsn'])
    if args.refresh_item_groups:
        result = refresh_item_groups(mp, ErpCatalog(config), site=config['site_key'])
        print(json.dumps(dict(result, status='item_groups_recorded'), sort_keys=True))
        return 0
    if not args.confirm_live_writes:
        peek = preview_catalog_requests(mp, site=config['site_key'], limit=args.limit,
                                        stale_minutes=args.stale_minutes)
        print(json.dumps(dict(peek, status='preview', note='No change kept. Pass --confirm-live-writes to process.'),
                         sort_keys=True))
        return 0
    summary = process_catalog_requests(mp, ErpCatalog(config), WooCatalog(config), site=config['site_key'],
                                       limit=args.limit, stale_minutes=args.stale_minutes)
    settled = all(row.get('status') == 'completed' for row in summary['processed'])
    print(json.dumps(dict(summary, status='ok' if settled else 'attention'), sort_keys=True))
    return 0 if settled else 1


if __name__ == '__main__':
    sys.exit(main())
