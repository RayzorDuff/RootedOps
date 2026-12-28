#!/usr/bin/env python3
"""Disposable end-to-end check of native variable product families (RootedOps #238).

Drives the real catalog request worker between a disposable MushroomProcess database, a disposable
WooCommerce and a disposable ERPNext, using synthetic lawful gourmet and functional fixtures:
operator actions in MushroomProcess, family parent and variation creation, review and publication,
activation, stock publication, a mixed order and package-to-order packaging.

Run only from scripts/commerce_woo_webhook_ci.sh. The database connection comes from the libpq
environment. Writes storefront facts for the browser check to the file named by --facts.
"""
import argparse
import base64
import hashlib
import hmac
import io
import json
import os
from decimal import Decimal
from pathlib import Path
import subprocess
import sys
import time
import traceback
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
sys.path.insert(0, str(ROOT / 'scripts'))
import catalog_mapping as cm
import inbox as inbox_module
import orders
import catalog_automation as automation
import commerce_lc_retirement_preflight as preflight
import commerce_stock_publish_local as stock_publisher
from commerce_catalog_requests import Database, ErpCatalog, WooCatalog

SITE = 'shop-test.danks.store'  # the staging storefront that erp-test.danks.store accepts
ITEM_GROUP = 'Native Fixture Items'
PRICE_LIST = 'Native Woo USD'


def expect(ok, message):
    if not ok:
        raise AssertionError(message)


class Fixture:
    def __init__(self, mp):
        self.mp = mp

    def sql(self, statement, *params):
        with self.mp.connect() as db:
            cursor = db.execute(statement, params)
            rows = cursor.fetchall() if cursor.description else []
            db.commit()
        return rows

    def one(self, statement, *params):
        rows = self.sql(statement, *params)
        return rows[0][0] if rows else None

    def rpc(self, function, **payload):
        body = self.one(f'SELECT public.{function}(%s::jsonb)', json.dumps(payload, default=str))
        return json.loads(body) if isinstance(body, str) else body

    def operator(self, **payload):
        return self.rpc('mp_catalog_operator', operator='ci-operator', reason='Synthetic CI review of this product',
                        **payload)

    def revision(self, ec):
        return self.one('SELECT revision FROM public.mp_catalog_mappings WHERE ecommerce_id=%s', ec)

    def seed(self):
        # Families and culture specifications need the administrator permission.
        self.sql("SELECT public.mp_setting_grant_admin('ci-operator', 'ci')")
        self.sql("""INSERT INTO public.strains(strain_id, species_strain, active) VALUES
            ('CIF-REISHI','Synthetic Reishi',true), ('CIF-TURKEY','Synthetic Turkey Tail',true),
            ('CIF-OYSTER','Synthetic Blue Oyster',true), ('CIF-LION','Synthetic Lions Mane',true)""")
        self.sql("""INSERT INTO public.items(item_id, name, category, active) VALUES
            ('CIF-BAG-25','Synthetic grow bag 2.5 lb','fruiting_block',true),
            ('CIF-BAG-50','Synthetic grow bag 5 lb','fruiting_block',true),
            ('CIF-SYRINGE','Synthetic LC syringe','lc_syringe',true),
            ('CIF-FLASK','Synthetic LC flask','lc_flask',true)""")
        self.sql("""INSERT INTO public.locations(name, active, type) VALUES ('CIF-STORE', true, 'Storage')""")
        self.rpc('mp_catalog_worker', action='record_item_groups', provider='woocommerce', site_key=SITE,
                 actor='ci', item_groups=[{'name': ITEM_GROUP}])

    def family(self, key, title, attributes):
        saved = self.rpc('mp_product_family', action='save', operator='ci-operator', family_key=key, title=title,
                         site_key=SITE, catalog_visibility='visible', attributes=attributes,
                         short_description=f'{title}.',
                         full_description=f'<p>{title} family description.</p>')
        self.rpc('mp_product_family', action='approve', operator='ci-operator', family_key=key,
                 expected_revision=str(saved['revision']))

    def variation(self, family, name, item, strain, status, values, price):
        sku = 'CIF-' + name.upper().replace(' ', '-').replace('.', '')
        ec = self.operator(action='create_draft', name=name, provider='woocommerce', site_key=SITE, external_sku=sku,
                           item_id=self.one('SELECT nocopk FROM public.items WHERE item_id=%s', item),
                           strain_id=self.one('SELECT nocopk FROM public.strains WHERE strain_id=%s', strain),
                           status=status)['ecommerce_id']
        if family:
            self.rpc('mp_product_family', action='add_variation', operator='ci-operator', family_key=family,
                     ecommerce_id=str(ec), values=values)
        self.operator(action='request_creation', ecommerce_id=ec, expected_revision=self.revision(ec),
                      product={'public_title': name, 'price': price, 'category': ITEM_GROUP})
        return {'ecommerce_id': ec, 'sku': sku, 'price': price, 'name': name, 'values': values}


def run_worker(mp, erp, woo, label):
    done = automation.run_catalog_requests(mp, erp, woo, site=SITE, limit=25, processor='ci/product-families')
    bad = [row for row in done.get('processed', []) if row.get('status') != 'completed']
    expect(done['status'] != 'error' and not bad, f'{label}: {json.dumps(done, default=str)[:1500]}')


def build(fixture, erp, woo):
    """Create, publish and activate three families. Returns the variations by name."""
    mp = fixture.mp
    fixture.seed()
    fixture.family('grow-bags', 'Synthetic Grow Bags',
                   [{'label': 'Strain'}, {'label': 'Weight', 'kind': 'weight', 'unit': 'lb'}])
    fixture.family('gourmet-lc', 'Synthetic Gourmet Liquid Culture', [{'label': 'Strain'}])
    fixture.family('functional-lc', 'Synthetic Functional Liquid Culture', [{'label': 'Strain'}])
    rows = [fixture.variation(*args) for args in (
        ('grow-bags', 'Reishi bag 2.5', 'CIF-BAG-25', 'CIF-REISHI', '', {'weight': '2.5'}, '20.00'),
        ('grow-bags', 'Reishi bag 5', 'CIF-BAG-50', 'CIF-REISHI', 'Fully Colonized', {'weight': '5'}, '30.00'),
        ('grow-bags', 'Turkey bag 5', 'CIF-BAG-50', 'CIF-TURKEY', '', {'weight': '5'}, '31.00'),
        ('gourmet-lc', 'Oyster culture', 'CIF-SYRINGE', 'CIF-OYSTER', '', {}, '15.00'),
        ('functional-lc', 'Lions Mane culture', 'CIF-SYRINGE', 'CIF-LION', '', {}, '16.00'),
        (None, 'Turkey bag 2.5', 'CIF-BAG-25', 'CIF-TURKEY', '', {}, '12.50'))]
    run_worker(mp, erp, woo, 'creation')
    for row in rows:
        ec = row['ecommerce_id']
        product, variation, code = fixture.sql(
            'SELECT external_product_id, external_variation_id, erp_item_code FROM public.ecommerce WHERE nocopk=%s', ec)[0]
        expect(product and code and bool(variation) == (row['name'] != 'Turkey bag 2.5'),
               f'identities of {row["name"]}')
        row.update(woo_product=product, woo_variation=variation, erp_item=code)
        # The operator's editorial review in ERPNext.
        content = erp.get_content(code)
        erp.publish_content(code, content.get('modified'))
        fixture.operator(action='request_editorial_check', ecommerce_id=ec, expected_revision=fixture.revision(ec))
    run_worker(mp, erp, woo, 'editorial check')
    for row in rows:
        ec = row['ecommerce_id']
        fixture.operator(action='request_publication', ecommerce_id=ec, expected_revision=fixture.revision(ec),
                         confirm_publication=True)
    run_worker(mp, erp, woo, 'publication')
    for row in rows:
        ec = row['ecommerce_id']
        ready = fixture.operator(action='readiness', ecommerce_id=ec)
        fixture.operator(action='activate', ecommerce_id=ec, expected_revision=fixture.revision(ec),
                         confirmed_live_impact=True, acknowledged_warnings=ready['activation']['acknowledgement_required'])
    return {row['name']: row for row in rows}


def publish_stock(fixture, woo_stock, rows, revision):
    """Publish MushroomProcess availability through the storefront stock endpoint."""
    available = {r[0]: r[1] for r in fixture.sql(
        'SELECT ecommerce_id, available_quantity FROM public.mp_commerce_inventory()')}
    products = []
    for row in rows.values():
        key = fixture.one('SELECT source_key FROM public.mp_catalog_mappings WHERE ecommerce_id=%s', row['ecommerce_id'])
        parent = {'parent_woo_id': int(row['woo_product'])} if row['woo_variation'] else {}
        represented = dict(fixture.sql(
            "SELECT external_order_id||':'||line_id, quantity::int FROM public.mp_commerce_reservations "
            'WHERE ecommerce_id=%s', row['ecommerce_id']))
        products.append({'woo_id': int(row['woo_variation'] or row['woo_product']), **parent,
                         'sku': row['sku'], 'source_key': key,
                         'available': int(available.get(row['ecommerce_id'], 0)), 'represented': represented})
    receipt = woo_stock({'revision': 1000 + revision, 'products': products})
    expect(receipt['status'] == 'published', f'stock publication {receipt}')
    return {r['woo_id']: r for r in receipt['products']}


def publisher_hashes_match(fixture, rows):
    """The stock publisher must hash what publication verified, or every stock run reports drift (MP #198)."""
    source = stock_publisher.PHP
    functions = source[source.index('function rootedops_editorial_hash('):source.index('$snapshot = $input')]
    ids = [int(row['woo_variation'] or row['woo_product']) for row in rows.values()]
    for row in rows.values():
        parent = bridge('GET', f"/wp-json/wc/v3/products/{row['woo_product']}?context=edit")
        variation = bridge('GET', f"/wp-json/wc/v3/products/{row['woo_product']}/variations/{row['woo_variation']}?context=edit") \
            if row['woo_variation'] else None
        native = subprocess.run(
            [os.environ['COMMERCE_WP_CLI'], 'eval', functions + (
                '$p = wc_get_product(%d); echo "FIELDS=" . wp_json_encode(rootedops_editorial_fields($p, '
                '$p->get_parent_id() ? wc_get_product($p->get_parent_id()) : $p)), "\\n";')
             % int(row['woo_variation'] or row['woo_product'])], check=True, capture_output=True, text=True).stdout
        expect(json.loads(next(l for l in native.splitlines() if l.startswith('FIELDS='))[7:])
               == cm.editorial_field_hashes(parent, variation), f'stock editorial field hashes of {row}')
    code = functions + ('$out = array(); foreach (%s as $id) { $p = wc_get_product($id); '
                        '$out[$id] = rootedops_editorial_hash_for_product($p); } '
                        'echo "HASHES=" . wp_json_encode($out), "\\n";') % json.dumps(ids)
    run = subprocess.run([os.environ['COMMERCE_WP_CLI'], 'eval', code], check=True, capture_output=True, text=True)
    hashes = json.loads(next(line for line in run.stdout.splitlines() if line.startswith('HASHES='))[7:])
    for name, row in rows.items():
        stored = fixture.one('SELECT woo_editorial_hash FROM public.mp_catalog_mappings WHERE ecommerce_id=%s',
                             row['ecommerce_id'])
        expect(hashes[str(row['woo_variation'] or row['woo_product'])] == stored, f'stock editorial hash of {name}')


def package_to_order(fixture, rows, woo_order):
    """Reviewed specifications, a mixed order, then packaging the held syringes."""
    for name, strain, category in (('Oyster culture', 'CIF-OYSTER', 'gourmet'),
                                   ('Lions Mane culture', 'CIF-LION', 'functional')):
        ec = rows[name]['ecommerce_id']
        fixture.rpc('mp_lc_admin', action='save', operator='ci-operator', ecommerce_id=str(ec), syringe_ml='10',
                    loss_ml='0.5', residual_ml='2', reserve_ml='10', shelf_life_days='90', flask_stages=['Fridge'],
                    eligibility_category=category, eligibility_note='Synthetic culinary culture',
                    eligibility_confirmed='true')
        expect(fixture.one('SELECT public.mp_lc_capacity(%s)', ec) == 0, 'capacity without a flask')
        if name == 'Oyster culture':
            fixture.sql("""INSERT INTO public.lots(lot_id, item_id, strain_id, item_category_mat, status, location_id,
                  remaining_volume_ml, total_volume_ml, use_by, qty, created_at)
                SELECT 'CIF-FLASK-1', i.nocopk, s.nocopk, 'lc_flask', 'Fridge', l.nocopk, 55, 55, CURRENT_DATE+40, 1, now()
                FROM public.items i, public.strains s, public.locations l
                WHERE i.item_id='CIF-FLASK' AND s.strain_id=%s AND l.name='CIF-STORE'""", strain)
    ec = rows['Oyster culture']['ecommerce_id']
    expect(fixture.one('SELECT public.mp_lc_capacity(%s)', ec) == 4, 'per flask capacity')
    stock = woo_order['publish'](1)
    oyster, lion = int(rows['Oyster culture']['woo_variation']), int(rows['Lions Mane culture']['woo_variation'])
    expect((stock[oyster]['quantity'], stock[lion]['quantity']) == (4, 0), f'published {stock}')
    expect(stock[lion]['woo_status'] == 'publish', 'an out-of-stock variation stays published')

    # One packaged grow bag exists, so the order mixes existing inventory with package-to-order culture.
    fixture.sql("""INSERT INTO public.products(product_id, item_id, strain_id, storage_location_id, use_by, net_weight_oz)
        SELECT 'CIF-PRODUCT-1', i.nocopk, s.nocopk, l.nocopk, CURRENT_DATE+20, 80
        FROM public.items i, public.strains s, public.locations l
        WHERE i.item_id='CIF-BAG-50' AND s.strain_id='CIF-TURKEY' AND l.name='CIF-STORE'""")
    fixture.sql("""INSERT INTO public.products(product_id, item_id, strain_id, storage_location_id, use_by, net_weight_oz)
        SELECT 'CIF-PRODUCT-2', i.nocopk, s.nocopk, l.nocopk, CURRENT_DATE+20, 40
        FROM public.items i, public.strains s, public.locations l
        WHERE i.item_id='CIF-BAG-25' AND s.strain_id='CIF-REISHI' AND l.name='CIF-STORE'""")
    turkey = int(rows['Turkey bag 5']['woo_variation'])
    stock = woo_order['publish'](2)
    small, large = (int(rows[n]['woo_variation']) for n in ('Reishi bag 2.5', 'Reishi bag 5'))
    expect((stock[turkey]['quantity'], stock[small]['quantity'], stock[large]['quantity']) == (1, 1, 0),
           f'existing inventory {stock}')
    bag = rows['Reishi bag 2.5']
    order = woo_order['create']([(rows['Oyster culture'], 2), (rows['Turkey bag 5'], 1)])
    lines = [{'line_id': str(line['id']), 'quantity': line['quantity'],
              'ecommerce_id': next(r['ecommerce_id'] for r in rows.values()
                                   if int(r['woo_variation'] or 0) == line['variation_id']),
              'erp_item_code': next(r['erp_item'] for r in rows.values()
                                    if int(r['woo_variation'] or 0) == line['variation_id'])}
             for line in order['line_items']]
    expect(bag['erp_item'] not in {l['erp_item_code'] for l in lines}, 'exact variation identity')
    event = {'schema_version': '1', 'provider': 'woocommerce', 'site_key': SITE, 'external_order_id': str(order['id']),
             'event_id': f'ci-{order["id"]}-1', 'revision': 1, 'status': 'processing', 'currency': 'USD',
             'total': order['total'], 'refunds': [], 'lines': lines}
    result = fixture.one('SELECT public.mp_commerce_ingest(%s::jsonb)', json.dumps(event))
    expect(result == 'applied', f'intake {result}')
    expect(fixture.one('SELECT public.mp_commerce_ingest(%s::jsonb)', json.dumps(event)) == 'duplicate', 'duplicate')
    expect(fixture.one('SELECT sum(syringes) FROM public.mp_lc_allocations WHERE external_order_id=%s',
                       str(order['id'])) == 2, 'flask hold')
    fixture.sql('UPDATE public.mp_commerce_orders SET reservation_confirmed=true WHERE external_order_id=%s',
                str(order['id']))
    stock = woo_order['publish'](3)
    expect(stock[oyster]['quantity'] == 2 and stock[turkey]['quantity'] == 0, f'held syringes leave availability {stock}')
    location = fixture.one("SELECT nocopk FROM public.locations WHERE name='CIF-STORE'")
    packed = fixture.rpc('mp_lc_fulfillment', action='prepare', operator='ci-operator', site_key=SITE,
                         request_id='44444444-4444-4444-4444-444444444444', external_order_id=str(order['id']),
                         line_id=next(l['line_id'] for l in lines if l['ecommerce_id'] == ec), lot_code='CIF-FLASK-1', count='2', location_id=location)
    expect(packed['status'] == 'prepared' and len(packed['products']) == 2, f'packaging {packed}')
    stock = woo_order['publish'](4)
    expect(stock[oyster]['quantity'] == 2, f'packaging does not change availability {stock}')
    return order


def explain_refusal(body):
    """Replay a refused synthetic staging request inside ERPNext to print its reason, then roll back."""
    if not body or 'payload' not in body:
        return
    program = """
import sys, traceback, frappe
frappe.init(site='erp-test.danks.store', sites_path='.')
frappe.connect()
frappe.set_user('Administrator')
from rootedops_commerce.order_service import stage_order
try:
    stage_order.__wrapped__(sys.stdin.read())
except Exception:
    traceback.print_exc()
finally:
    frappe.db.rollback()
"""
    subprocess.run(['docker', 'exec', '-i', '-w', '/home/frappe/frappe-bench/sites', 'commerce-erp-http',
                    '../env/bin/python', '-c', program], input=body['payload'], text=True, check=False)


def lifecycle(fixture, rows, publish):
    """Real Woo orders through the signed inbox, MushroomProcess and ERPNext Sales Orders.

    Payment capture is synthetic (no processor exists here). The taxed, booked and refunded order is in
    scripts/commerce_taxed_order_ci.py.
    """
    mp = fixture.mp
    secret, token = 'synthetic-native-family-webhook-secret', 'token synthetic-native-woo-key:synthetic-native-woo-secret'
    with mp.connect() as db:
        db.execute((ROOT / 'integrations/commerce/inbox.sql').read_text())
    inbox = inbox_module.Inbox(mp.connect)
    record_failure = inbox.fail

    def explain(claim, error_code, *args, **kwargs):
        # The inbox deliberately stores no exception text; synthetic fixture data is safe to show.
        traceback.print_exc()
        return record_failure(claim, error_code, *args, **kwargs)

    inbox.fail = explain
    inventory = inbox_module.PostgresInventory(mp.connect)

    def erp(url, authorization, method, body):
        try:
            return erp_call(None, token, url.replace('https://erp-test.danks.store', ''), method, body)
        except Exception:
            explain_refusal(body)
            raise

    target = inbox_module.ReviewedERP('https://erp-test.danks.store', token, {}, erp, mapping_policy=dict(
        company='Native Woo Fixture', currency='USD', selling_price_list=PRICE_LIST,
        guest_customer='Native Woo Guest', allow_zero_tax_fixture=True))

    def site_config(key, value):
        subprocess.run(['docker', 'exec', '-w', '/home/frappe/frappe-bench', 'commerce-erp-http', 'bench', '--site',
                        'erp-test.danks.store', 'set-config', '--parse', key, repr(value)], check=True,
                       capture_output=True, text=True)
        time.sleep(65)  # The running ERPNext server keeps its site settings for up to a minute.

    site_config('commerce_clover_capture_pilot', {'enabled': True})
    mappings = {str(r['woo_variation'] or r['woo_product']): {
        'sku': r['sku'], 'ecommerce_id': r['ecommerce_id'], 'erp_item_code': r['erp_item'],
        'product_id': int(r['woo_product'])} for r in rows.values()}
    config = {SITE: dict(pilot_items={r['erp_item'] for r in rows.values()}, mappings=mappings,
                         gateways={'clover_payments': 'clover', '': 'manual_unpaid'},
                         reviewed_mapping=True, clover_capture_pilot=True)}

    fixture.sql("""INSERT INTO public.locations(name, active, type) SELECT 'Shipped', true, 'Terminal'
        WHERE NOT EXISTS (SELECT 1 FROM public.locations
                          WHERE active AND regexp_replace(lower(name), '[^a-z0-9]', '', 'g') = 'shipped')""")
    fixture.sql("""INSERT INTO public.products(product_id, item_id, strain_id, storage_location_id, use_by, net_weight_oz)
        SELECT 'CIF-LIFE-' || s.strain_id || '-' || n, i.nocopk, s.nocopk, l.nocopk, CURRENT_DATE+20, 40
        FROM generate_series(1, 6) n, public.items i, public.strains s, public.locations l
        WHERE i.item_id='CIF-BAG-25' AND s.strain_id IN ('CIF-TURKEY', 'CIF-REISHI') AND l.name='CIF-STORE'""")

    simple, bag, oyster = (rows[n] for n in ('Turkey bag 2.5', 'Reishi bag 2.5', 'Oyster culture'))
    watched = (simple, bag, oyster)

    def available():
        found = dict(fixture.sql('SELECT ecommerce_id, available_quantity::int FROM public.mp_commerce_inventory()'))
        return tuple(found[r['ecommerce_id']] for r in watched)

    def reserved(order):
        found = dict(fixture.sql('SELECT ecommerce_id, sum(quantity)::int FROM public.mp_commerce_reservations '
                                 'WHERE external_order_id=%s GROUP BY 1', str(order['id'])))
        return tuple(found.get(r['ecommerce_id'], 0) for r in watched)

    def held(order):
        return fixture.one('SELECT coalesce(sum(syringes), 0)::int FROM public.mp_lc_allocations '
                           'WHERE external_order_id=%s', str(order['id']))

    stock_revision = [10]

    def store_matches_inventory(label):
        stock_revision[0] += 1
        published = publish(stock_revision[0])
        shown = tuple(published[int(r['woo_variation'] or r['woo_product'])]['quantity'] for r in watched)
        expect(shown == available(), f'{label}: store {shown} differs from inventory {available()}')

    def place(wanted, *, coupon=None, method='clover_payments'):
        body = {'set_paid': True, 'payment_method': method, 'customer_id': 0, 'line_items': [
            dict({'product_id': int(r['woo_product']), 'quantity': q},
                 **({'variation_id': int(r['woo_variation'])} if r['woo_variation'] else {})) for r, q in wanted]}
        if method:
            body['transaction_id'] = f'synthetic-capture-{time.monotonic_ns()}'
        if coupon:
            body['coupon_lines'] = [{'code': coupon}]
        return bridge('POST', '/wp-json/wc/v3/orders', body)

    def snapshot(order, change=None, *, refund=None):
        """Apply a store change, then return the order exactly as the store reports it."""
        if change or refund:
            time.sleep(1.1)  # Woo orders revisions by whole seconds.
        if refund:
            bridge('POST', f'/wp-json/wc/v3/orders/{order["id"]}/refunds', {'amount': refund, 'api_refund': False})
        if change:
            bridge('PUT', f'/wp-json/wc/v3/orders/{order["id"]}', change)
        return bridge('GET', f'/wp-json/wc/v3/orders/{order["id"]}')

    def deliver(order):
        raw = json.dumps(order).encode()
        signature = base64.b64encode(hmac.digest(secret.encode(), raw, 'sha256')).decode()
        received = inbox.receive(raw, signature, secrets=[secret], site=SITE, unpaid_pilot=True)
        while inbox_module.deliver_one(inbox, inventory, target, site=SITE, pilot_configs=config):
            pass
        receipts = inbox.order_status(('woocommerce', SITE, str(order['id'])))
        expect(all(r['state'] == 'done' for r in receipts),
               f'delivery of order {order["id"]}: {[(r["state"], r["last_error"]) for r in receipts]}')
        return received, receipts

    def sales_order(order):
        names = fixture.sql('SELECT sales_order FROM public.mp_commerce_erp_links WHERE external_order_id=%s',
                            str(order['id']))
        expect(len(names) == 1, f'one ERPNext order for Woo order {order["id"]}: {names}')
        document = erp_call(None, token, '/api/resource/Sales%20Order/' + quote(names[0][0]))['data']
        expect(Decimal(str(document['grand_total'])) == Decimal(order['total']),
               f'ERPNext total {document["grand_total"]} differs from Woo {order["total"]}')
        booked, sold = {}, {}
        for row in document['items']:
            booked[row['item_code']] = booked.get(row['item_code'], 0) + int(row['qty'])
        for line in order['line_items']:
            item = mappings[str(line['variation_id'] or line['product_id'])]['erp_item_code']
            sold[item] = sold.get(item, 0) + line['quantity']
        expect(booked == sold, f'ERPNext lines {booked} differ from Woo {sold}')
        return document['name']

    for code, percent in (('cif-ten', '10'), ('cif-free', '100')):
        bridge('POST', '/wp-json/wc/v3/coupons', {'code': code, 'discount_type': 'percent', 'amount': percent})
    store_matches_inventory('before the orders')
    start = available()

    # A discounted order mixing a simple product, a stocked variation and a package-to-order variation.
    order = place([(simple, 2), (bag, 1), (oyster, 1)], coupon='cif-ten')
    expect(Decimal(order['discount_total']) > 0, 'the coupon was applied')
    paid = snapshot(order)
    deliver(paid)
    expect((reserved(order), held(order)) == ((2, 1, 1), 1), f'reservations {reserved(order)}, holds {held(order)}')
    expect(available() == (start[0] - 2, start[1] - 1, start[2] - 1), f'availability {available()} from {start}')
    booked = sales_order(paid)
    store_matches_inventory('after a mixed discounted order')
    events = 'SELECT count(*) FROM public.mp_commerce_events WHERE external_order_id=%s'
    seen = fixture.one(events, str(order['id']))
    received, _ = deliver(paid)
    expect(received['duplicate'] and fixture.one(events, str(order['id'])) == seen
           and reserved(order) == (2, 1, 1), 'a repeated webhook changes nothing')

    # A partial refund that arrives late, after the cancellation that followed it.
    refunded = snapshot(order, refund='2.00')
    cancelled = snapshot(order, {'status': 'cancelled'})
    deliver(cancelled)
    expect((reserved(order), held(order), available()) == ((0, 0, 0), 0, start), f'cancellation: {available()}')
    deliver(refunded)
    expect((reserved(order), available()) == ((0, 0, 0), start), 'an older event must not reserve again')
    expect(sales_order(cancelled) == booked, 'the same ERPNext order follows the whole lifecycle')
    store_matches_inventory('after cancellation')

    # Partial then full refund releases the reservation only when nothing is left of the order.
    order = place([(bag, 2)])
    deliver(snapshot(order))
    partly = snapshot(order, refund='5.00')
    deliver(partly)
    expect(reserved(order) == (0, 2, 0) and partly['status'] == 'processing', f'partial refund {reserved(order)}')
    rest = str(Decimal(partly['total']) - Decimal('5.00'))
    full = snapshot(order, {'status': 'refunded'}, refund=rest)
    deliver(full)
    expect((reserved(order), available()) == ((0, 0, 0), start), f'full refund: {available()}')
    expect(fixture.one("SELECT jsonb_array_length(snapshot->'refunds') FROM public.mp_commerce_orders "
                       'WHERE external_order_id=%s', str(order['id'])) == 2, 'both refunds are recorded once')
    sales_order(full)
    store_matches_inventory('after refunds')

    # Partial fulfillment, then cancellation of the remainder. Shipped history stays.
    order = place([(simple, 1), (bag, 2)])
    deliver(snapshot(order))
    # Stands in for the accounting confirmation, which needs a processor this fixture does not have.
    fixture.sql('UPDATE public.mp_commerce_orders SET reservation_confirmed=true WHERE external_order_id=%s',
                str(order['id']))
    line = next(l for l in order['line_items'] if not l['variation_id'])
    product = fixture.one("SELECT nocopk FROM public.products WHERE product_id='CIF-LIFE-CIF-TURKEY-1'")
    before = available()
    packet = ('SELECT public.mp_commerce_ship_products(%s, %s, %s, %s, %s::jsonb)', 'woocommerce', SITE,
              str(order['id']), 'cif-movement-1', json.dumps([{'line_id': str(line['id']), 'product_ids': [product]}]))
    expect(fixture.one(*packet) == 'partial' and fixture.one(*packet) == 'duplicate', 'partial shipment once')
    expect(available() == before and reserved(order) == (0, 2, 0), f'shipping moves held stock only: {available()}')
    deliver(snapshot(order, {'status': 'cancelled'}))
    expect((reserved(order), available()) == ((0, 0, 0), (start[0] - 1, start[1], start[2])), f'{available()}')
    expect(fixture.one('SELECT count(*) FROM public.mp_commerce_shipped_products WHERE external_order_id=%s',
                       str(order['id'])) == 1, 'shipment history is preserved')
    store_matches_inventory('after partial fulfillment')

    # A free order needs a reviewed accounting treatment before ERPNext accepts it.
    order = place([(bag, 1)], coupon='cif-free', method='')
    free = snapshot(order)
    expect(Decimal(free['total']) == 0, f'fully discounted total {free["total"]}')
    normalized = orders.normalize_order(free, orders.woo_source(json.dumps(free).encode(), SITE, 'ci-digest')[1],
                                        **config[SITE])
    site_config('commerce_zero_balance_fixture', {str(order['id']): {
        'commercial_sha256': normalized['commercial_sha256'], 'treatment': 'owner_distribution',
        'review_reference': 'CI-SYNTHETIC-FREE'}})
    deliver(free)
    expect(reserved(order) == (0, 1, 0), f'a free variation is still reserved {reserved(order)}')
    sales_order(free)
    deliver(snapshot(order, {'status': 'cancelled'}))
    expect((reserved(order), held(order)) == ((0, 0, 0), 0), 'cancellation of a free order')
    store_matches_inventory('after a free order')


def retirement(fixture, woo):
    """An old standalone culture listing: refused while anything is outstanding, then retired keeping history.

    ``woo`` performs one WooCommerce REST request. Uses the operator preflight and its read-only snapshot.
    """
    # Its own strain: earlier scenarios leave packaged syringes that would count as this listing's stock.
    fixture.sql("INSERT INTO public.strains(strain_id, species_strain, active) VALUES "
                "('CIF-OLD', 'Synthetic old Oyster', true)")
    listing = woo('POST', '/wp-json/wc/v3/products', {
        'name': 'Synthetic old Oyster culture', 'type': 'simple', 'sku': 'CIF-OLD-LC', 'regular_price': '12.00',
        'status': 'publish', 'manage_stock': True, 'stock_quantity': 0, 'backorders': 'no'})
    woo_id = int(listing['id'])
    ec = fixture.operator(action='create_draft', name='Old Oyster culture', provider='woocommerce', site_key=SITE,
                          external_sku='CIF-OLD-LC', external_product_id=str(woo_id), erp_item_code='CIF-OLD-LC',
                          source_key='src:CIF-OLD-LC', status='',
                          item_id=fixture.one("SELECT nocopk FROM public.items WHERE item_id='CIF-SYRINGE'"),
                          strain_id=fixture.one("SELECT nocopk FROM public.strains WHERE strain_id='CIF-OLD'")
                          )['ecommerce_id']
    fixture.sql('UPDATE public.ecommerce SET sync_enabled=true WHERE nocopk=%s', ec)

    def assess():
        snapshot = subprocess.run(['psql', '-X', '-At', '-v', f'ids={woo_id}', '-f',
                                   str(ROOT / 'scripts/commerce_lc_retirement_preflight.sql')],
                                  check=True, capture_output=True, text=True).stdout
        return preflight.report([woo_id], json.loads(snapshot), lambda path: woo('GET', '/wp-json/wc/v3/' + path)
                                )['listings'][0]

    def event(order, status, revision):
        body = {'schema_version': '1', 'provider': 'woocommerce', 'site_key': SITE, 'external_order_id': str(order),
                'event_id': f'ci-retire-{order}-{revision}', 'revision': revision, 'status': status,
                'currency': 'USD', 'total': '12.00', 'refunds': [],
                'lines': [{'line_id': '1', 'quantity': 1, 'ecommerce_id': ec, 'erp_item_code': 'CIF-OLD-LC'}]}
        return fixture.one('SELECT public.mp_commerce_ingest(%s::jsonb)', json.dumps(body))

    ready = assess()
    expect(ready['ready'] and ready['plan'], f'an empty unordered listing is eligible: {ready["blockers"]}')
    # While one syringe is still on hand an order can be taken, and the listing must then be refused.
    fixture.sql("""INSERT INTO public.products(product_id, item_id, strain_id, storage_location_id, use_by)
        SELECT 'CIF-OLD-SYRINGE', i.nocopk, s.nocopk, l.nocopk, CURRENT_DATE+20
        FROM public.items i, public.strains s, public.locations l
        WHERE i.item_id='CIF-SYRINGE' AND s.strain_id='CIF-OLD' AND l.name='CIF-STORE'""")
    expect('in stock' in ' | '.join(assess()['blockers']), 'physical stock blocks retirement')
    order = woo('POST', '/wp-json/wc/v3/orders', {'status': 'on-hold', 'line_items': [
        {'product_id': woo_id, 'quantity': 1}]})['id']
    expect(event(order, 'on-hold', 1) == 'applied', 'intake of the old listing order')
    blocked = ' | '.join(assess()['blockers'])
    expect('open order' in blocked and 'unfinished order line' in blocked, f'outstanding commitments: {blocked}')
    woo('PUT', f'/wp-json/wc/v3/orders/{order}', {'status': 'cancelled'})
    expect(event(order, 'cancelled', 2) == 'applied', 'cancellation')
    fixture.sql("DELETE FROM public.products WHERE product_id='CIF-OLD-SYRINGE'")
    expect(assess()['ready'], 'eligible again after the commitment ended')

    history = ("SELECT (SELECT count(*) FROM public.mp_commerce_orders WHERE external_order_id=%s), "
               '(SELECT count(*) FROM public.mp_catalog_mappings WHERE ecommerce_id=%s), '
               '(SELECT erp_item_code FROM public.ecommerce WHERE nocopk=%s)')
    before = fixture.sql(history, str(order), ec, ec)
    # The documented retirement steps.
    fixture.sql('UPDATE public.ecommerce SET sync_enabled=false WHERE nocopk=%s', ec)
    woo('PUT', f'/wp-json/wc/v3/products/{woo_id}', {'status': 'private', 'stock_quantity': 0, 'backorders': 'no'})
    retired = woo('GET', f'/wp-json/wc/v3/products/{woo_id}')
    expect((retired['status'], retired['stock_quantity'], retired['sku']) == ('private', 0, 'CIF-OLD-LC'),
           f'retired listing {retired["status"]}')
    after, again = fixture.sql(history, str(order), ec, ec), assess()
    expect(again['ready'] and after == before, f'history is preserved: {before} {after} {again["blockers"]}')
    expect(str(woo('GET', f'/wp-json/wc/v3/orders/{order}')['line_items'][0]['product_id']) == str(woo_id),
           'the historical order still names the retired product')
    return woo_id


# Native adapters -------------------------------------------------------------------------------------

def bridge(method, path, body=None):
    """One WooCommerce REST request inside the disposable WordPress (no HTTP server needed)."""
    packet = base64.b64encode(json.dumps({'method': method, 'path': path, 'body': body}).encode()).decode()
    run = subprocess.run([os.environ['COMMERCE_WP_CLI'], 'eval-file',
                          str(ROOT / 'scripts/commerce_woo_rest_bridge_ci.php'), packet],
                         check=True, capture_output=True, text=True)
    reply = json.loads(next(line for line in run.stdout.splitlines() if line.startswith('BRIDGE='))[7:])
    if reply['status'] >= 400:
        raise HTTPError(path, reply['status'], json.dumps(reply['data'])[:500], {}, io.BytesIO(b''))
    return reply['data']


def woo_call(origin, authorization, path, method='GET', body=None):
    return bridge(method, path, body)


def erp_call(origin, authorization, path, method='GET', body=None):
    request = Request('http://127.0.0.1:8099' + path, data=None if body is None else json.dumps(body).encode(),
                      method=method, headers={'Host': 'erp-test.danks.store', 'Content-Type': 'application/json',
                                              'Authorization': authorization})
    try:
        with urlopen(request, timeout=60) as response:
            return json.load(response)
    except HTTPError as exc:
        print('ERPNext refused', method, path, exc.code, exc.read()[-1500:], file=sys.stderr)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--facts', required=True, type=Path)
    args = parser.parse_args(argv)
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('COMMERCE_STAGING_ONLY') != '1':
        raise SystemExit('Disposable CI only')
    cm.execute_new_product_request.__kwdefaults__['price_list'] = PRICE_LIST
    cm.execute_publication_request.__kwdefaults__['price_list'] = PRICE_LIST
    fixture = Fixture(Database(''))
    woo = WooCatalog({'woo_origin': 'https://woo.example.test', 'woo_authorization': 'bridge'}, call=woo_call)
    erp = ErpCatalog({'erp_origin': 'https://erp-test.danks.store',
                      'erp_authorization': 'token synthetic-native-woo-key:synthetic-native-woo-secret'},
                     call=erp_call)
    rows = build(fixture, erp, woo)
    publisher_hashes_match(fixture, rows)

    def publish(revision):
        return publish_stock(fixture, lambda body: bridge('POST', '/wp-json/rootedops/v1/inventory', body),
                             rows, revision)

    def create(wanted):
        return bridge('POST', '/wp-json/wc/v3/orders', {'set_paid': True, 'payment_method': 'bacs', 'line_items': [
            {'product_id': int(r['woo_product']), 'variation_id': int(r['woo_variation']), 'quantity': q}
            for r, q in wanted if q]})

    # The read-only lookup checkout tax uses: each variation resolves to its own Item, never the parent's.
    query = urlencode({'site_key': SITE, 'products': json.dumps([r['woo_variation'] for r in rows.values() if r['woo_variation']])})
    found = erp_call(None, 'token synthetic-native-woo-key:synthetic-native-woo-secret',
                     '/api/method/rootedops_commerce.item_tax_review.checkout_products?' + query)['message']['products']
    for row in rows.values():
        if not row['woo_variation']:
            continue
        mapping = found[str(row['woo_variation'])] or {}
        expect((mapping.get('item'), mapping.get('sku'), mapping.get('product_id'))
               == (row['erp_item'], row['sku'], int(row['woo_product'])), f'checkout identity of {row["name"]}: {mapping}')
    package_to_order(fixture, rows, {'publish': publish, 'create': create})
    lifecycle(fixture, rows, publish)
    retired = retirement(fixture, bridge)
    parents = {name: bridge('GET', f'/wp-json/wc/v3/products/{rows[name]["woo_product"]}')
               for name in ('Reishi bag 2.5', 'Oyster culture', 'Lions Mane culture')}
    args.facts.write_text(json.dumps({'bags': parents['Reishi bag 2.5']['permalink'],
                                      'culture': parents['Oyster culture']['permalink'],
                                      'functional': parents['Lions Mane culture']['permalink'],
                                      'out_of_stock_variation': int(rows['Lions Mane culture']['woo_variation']),
                                      'retired_product': retired, 'rows': rows}, default=str))
    print('PRODUCT_FAMILY_E2E=ok')


if __name__ == '__main__':
    main()
