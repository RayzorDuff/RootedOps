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
import subprocess
import tempfile
import time
from types import SimpleNamespace
from urllib.parse import quote, urlencode

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
sys.path.insert(0, str(ROOT / 'scripts'))
import catalog_automation as automation
import catalog_mapping as cm
import commerce_stock_publish_local as stock_publisher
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


def wordpress_php(arguments, *, input, **kwargs):
    """Run the maintained publisher's PHP in the disposable WordPress, which wp-cli has already loaded."""
    code = input.replace('<?php', '', 1).replace("require 'wp-load.php';", '', 1)
    return subprocess.run([os.environ['COMMERCE_WP_CLI'], 'eval', code], text=True, capture_output=True)


def publish_stock(mp, state):
    """One run of the production stock publisher, through MushroomProcess's restricted publisher function."""
    stock_mp = SimpleNamespace(connect=mp.connect, stock_interface=True)
    dest = SimpleNamespace(woo_origin='http://127.0.0.1:8100', wordpress_container='disposable')
    with cm.publication_guard(stock_mp):
        stock_publisher._locked(stock_mp, {'catalog_mode': 'dynamic_reviewed', 'site_key': SITE}, state,
                                wordpress_php, None, 0, dest)


def run(ready):
    mp, erp, woo = adapters()
    state = Path(tempfile.mkdtemp())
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
                publish_stock(mp, state)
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
    family = expected.pop('family', None)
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
    if family:
        verify_family(mp, family)
    print('APPSMITH_PUBLISH_STORE=ok')


def verify_family(mp, family):
    """One parent, one variation per strain, each with its own identity, price and availability."""
    rows = []
    for entry in family:
        with mp.connect() as db:
            product, variation, item, sku, drift = db.execute(
                'SELECT e.external_product_id, e.external_variation_id, e.erp_item_code, e.external_sku, '
                'm.editorial_drift_status FROM public.ecommerce e JOIN public.mp_catalog_mappings m '
                'ON m.ecommerce_id = e.nocopk WHERE e.nocopk=%s', (entry['ecommerce_id'],)).fetchone()
        sold = bridge('GET', f'/wp-json/wc/v3/products/{product}/variations/{variation}')
        expect((sold['sku'], Decimal(sold['regular_price']), sold['stock_quantity'])
               == (sku, Decimal(entry['price']), entry['stock']), f'family variation {entry}: {sold}')
        expect(drift == 'in_sync', f'family variation {sku} reports {drift}')
        rows.append((product, variation, item, sku))
    parent = bridge('GET', f'/wp-json/wc/v3/products/{rows[0][0]}')
    expect(len({r[0] for r in rows}) == 1 and parent['type'] == 'variable', f'one parent: {rows}')
    expect(sorted(parent['variations']) == sorted(int(r[1]) for r in rows), f'exactly two variations: {parent}')
    for column in (1, 2, 3):
        expect(len({r[column] for r in rows}) == len(rows), f'separate identities: {rows}')
    print(f'VERIFIED family: Woo {rows[0][0]} with variations {[r[1] for r in rows]}')

    # A genuine edit in WooCommerce is still found and named by the next stock runs, and clears when undone.
    ec = family[0]['ecommerce_id']
    product, variation = rows[0][0], rows[0][1]
    child = f'/wp-json/wc/v3/products/{product}/variations/{variation}'
    for path, field, label in ((child, 'description', 'variation description'),
                               (f'/wp-json/wc/v3/products/{product}', 'name', 'parent title')):
        original = bridge('GET', path + '?context=edit')[field]
        bridge('PUT', path, {field: 'Edited in WooCommerce'})
        wait_for_drift(mp, ec, ('drift_detected', f'WooCommerce changed since it was last verified: {label}'))
        bridge('PUT', path, {field: original})
        wait_for_drift(mp, ec, ('in_sync', None))
        print(f'VERIFIED drift: {label}')


def wait_for_drift(mp, ec, wanted, seconds=120):
    deadline = time.monotonic() + seconds
    while True:
        with mp.connect() as db:
            found = db.execute('SELECT editorial_drift_status, editorial_drift_detail FROM public.mp_catalog_mappings '
                               'WHERE ecommerce_id=%s', (ec,)).fetchone()
        if tuple(found) == wanted:
            return
        expect(time.monotonic() < deadline, f'mapping {ec}: expected {wanted}, found {tuple(found)}')
        time.sleep(3)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('run', 'verify'))
    parser.add_argument('path', type=Path)
    args = parser.parse_args()
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('COMMERCE_STAGING_ONLY') != '1':
        raise SystemExit('Disposable CI only')
    run(args.path) if args.command == 'run' else verify(args.path)
