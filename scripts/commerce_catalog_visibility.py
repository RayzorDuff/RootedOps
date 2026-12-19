#!/usr/bin/env python3
"""Apply reviewed MushroomProcess catalog visibility requests (MP migration 094).

Each request was saved and confirmed by an operator in Inventory & Commerce
Mapping. This worker changes only the WooCommerce `catalog_visibility` field of
the verified parent or simple product, then records Woo's readback. It never
publishes, prices, stocks or edits content. Without --confirm-live-woo-write it
makes no change and exits.

Private configuration (mode 0600 or a systemd credential named catalog.json):
  mp_dsn             libpq DSN of the restricted mp_catalog_worker login
  woo_origin         HTTPS storefront origin
  woo_authorization  WooCommerce REST Authorization header value
  site_key           MushroomProcess ledger site key (for example danks.store)
"""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrations/commerce'))
from catalog_mapping import execute_visibility_request
from private_config import read_private_json

sys.path.insert(0, str(Path(__file__).resolve().parent))
from commerce_catalog_tax import origin, request


class WooVisibility:
    """Minimal WooCommerce REST client: two reads and one field write."""

    def __init__(self, config):
        self.origin = origin(config['woo_origin'])
        self.authorization = config['woo_authorization']

    def _call(self, path, method='GET', body=None):
        return request(self.origin, self.authorization, '/wp-json/wc/v3/products/' + path,
                       method=method, body=body)

    @staticmethod
    def _id(value):
        text = str(value)
        if not text.isdigit() or text.startswith('0'):
            raise ValueError('Numeric Woo identity required')
        return text

    def get_product(self, product_id):
        return self._call(f'{self._id(product_id)}?context=edit')

    def get_variation(self, product_id, variation_id):
        return self._call(f'{self._id(product_id)}/variations/{self._id(variation_id)}?context=edit')

    def set_catalog_visibility(self, product_id, visibility):
        return self._call(f'{self._id(product_id)}', 'PUT', {'catalog_visibility': visibility})


class Database:
    def __init__(self, dsn):
        self.dsn = dsn

    def connect(self):
        import psycopg
        return psycopg.connect(self.dsn, connect_timeout=5, options='-c statement_timeout=15000')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--max-requests', type=int, default=1, choices=range(1, 26), metavar='1-25')
    parser.add_argument('--confirm-live-woo-write', action='store_true',
                        help='Required: apply reviewed visibility requests to the configured storefront')
    args = parser.parse_args(argv)
    config = read_private_json(args.config, expected_credential_names={'catalog.json'})
    if not args.confirm_live_woo_write:
        print(json.dumps({'status': 'not_run', 'reason': 'Pass --confirm-live-woo-write to apply reviewed requests'}))
        return 2
    mp, woo = Database(config['mp_dsn']), WooVisibility(config)
    results = []
    for _ in range(args.max_requests):
        outcome = execute_visibility_request(mp, woo, site=config['site_key'], actor='catalog-visibility-worker')
        if not outcome:
            break
        results.append({k: outcome.get(k) for k in ('request_id', 'status')})
    print(json.dumps({'status': 'ok', 'processed': results}, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
