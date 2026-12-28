#!/usr/bin/env python3
"""The automatic catalog worker and stock publisher for the browser publication check (disposable CI only).

``run`` repeats the maintained worker entry points until it is stopped, as the n8n schedules do. ``verify``
reads the disposable store and ERPNext after the browser journey and compares them with what was published.
"""
import argparse
import json
import os
from decimal import Decimal
from pathlib import Path
import sys
import time
from urllib.parse import quote, urlencode

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
sys.path.insert(0, str(ROOT / 'scripts'))
import catalog_automation as automation
import catalog_mapping as cm
import mp_publication
from commerce_catalog_requests import Database, ErpCatalog, WooCatalog
from commerce_product_family_ci import PRICE_LIST, bridge, erp_call, expect, woo_call

SITE = 'danks.store'  # only the ledger key the application gives new products; every endpoint is disposable
ERP_TOKEN = 'token synthetic-native-woo-key:synthetic-native-woo-secret'


def adapters():
    cm.execute_new_product_request.__kwdefaults__['price_list'] = PRICE_LIST
    cm.execute_publication_request.__kwdefaults__['price_list'] = PRICE_LIST
    woo = WooCatalog({'woo_origin': 'https://woo.example.test', 'woo_authorization': 'bridge'}, call=woo_call)
    erp = ErpCatalog({'erp_origin': 'https://erp-test.danks.store', 'erp_authorization': ERP_TOKEN}, call=erp_call)
    return Database(''), erp, woo


def run(ready):
    mp, erp, woo = adapters()
    config = {'catalog_mode': 'dynamic_reviewed', 'site_key': SITE, 'woo_origin': 'https://woo.example.test',
              'min_active_mappings': 0}
    os.environ['WOO_MP_AUTHORIZATION'] = 'bridge'

    def store(origin, authorization, verb, path, body=None, **kwargs):
        return bridge(verb, '/wp-json/rootedops/v1' + path, body)

    last = None
    while True:
        try:
            refreshed = automation.run_metadata_refresh(mp, erp, site=SITE, processor='ci/appsmith-metadata')
            done = automation.run_catalog_requests(mp, erp, woo, site=SITE, processor='ci/appsmith-catalog')
            if done['status'] not in ('idle', 'ok'):
                print('catalog', json.dumps(done, default=str)[:2000], flush=True)
            if not ready.exists() and refreshed.get('status') != 'error':
                print('metadata', json.dumps(refreshed, default=str)[:1000], flush=True)
                ready.touch()
            try:
                mp_publication.publish(mp, erp, config, request=store)
            except ValueError as error:
                if str(error) != last:
                    print('stock', error, flush=True)
                    last = str(error)
        except Exception as error:  # The database does not exist yet, or a step is retried on the next pass.
            if str(error) != last:
                print(type(error).__name__, str(error)[:800], flush=True)
                last = str(error)
        time.sleep(3)


def verify(published):
    mp, erp, woo = adapters()
    expected = json.loads(published.read_text())
    for name, row in expected.items():
        with mp.connect() as db:
            product, variation, item, sku = db.execute(
                'SELECT external_product_id, external_variation_id, erp_item_code, external_sku FROM public.ecommerce '
                'WHERE nocopk=%s', (row['ecommerce_id'],)).fetchone()
        parent = bridge('GET', f'/wp-json/wc/v3/products/{product}')
        sold = bridge('GET', f'/wp-json/wc/v3/products/{product}/variations/{variation}') if variation else parent
        expect(parent['status'] == 'publish' and sold['status'] == 'publish', f'{name}: {parent["status"]} {sold["status"]}')
        expect(parent['type'] == ('variable' if name == 'variation' else 'simple'), f'{name}: type {parent["type"]}')
        expect(sold['sku'] == sku and Decimal(sold['regular_price']) == Decimal(row['price']),
               f'{name}: SKU {sold["sku"]} price {sold["regular_price"]}')
        expect((sold['stock_quantity'], sold['backorders']) == (row['stock'], 'no'), f'{name}: stock {sold["stock_quantity"]}')
        document = erp_call(None, ERP_TOKEN, f'/api/resource/Item/{quote(item)}')['data']
        expect(not document['disabled'] and not document['has_variants'], f'{name}: ERPNext Item {item}')
        prices = erp_call(None, ERP_TOKEN, '/api/resource/Item%20Price?' + urlencode({
            'filters': json.dumps([['item_code', '=', item], ['price_list', '=', PRICE_LIST]]),
            'fields': json.dumps(['price_list_rate'])}))['data']
        expect([Decimal(str(p['price_list_rate'])) for p in prices] == [Decimal(row['price'])], f'{name}: prices {prices}')
        review = erp.get_classification(item)
        chosen = review.get('current') or review.get('scheduled') or {}
        expect((chosen.get('category'), chosen.get('reviewer')) == ('cultivation_supply', 'e2e-manager@example.com'),
               f'{name}: classification {review}')
        print(f'VERIFIED {name}: Woo {product}/{variation or "-"} {sku}, ERPNext {item}')
    print('APPSMITH_PUBLISH_STORE=ok')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('run', 'verify'))
    parser.add_argument('path', type=Path)
    args = parser.parse_args()
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('COMMERCE_STAGING_ONLY') != '1':
        raise SystemExit('Disposable CI only')
    run(args.path) if args.command == 'run' else verify(args.path)
