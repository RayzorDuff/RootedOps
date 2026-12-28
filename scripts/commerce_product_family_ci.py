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
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
sys.path.insert(0, str(ROOT / 'scripts'))
import catalog_mapping as cm
import catalog_automation as automation
import commerce_lc_retirement_preflight as preflight
from commerce_catalog_requests import Database, ErpCatalog, WooCatalog

SITE = 'danks.store'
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
        ('functional-lc', 'Lions Mane culture', 'CIF-SYRINGE', 'CIF-LION', '', {}, '16.00'))]
    run_worker(mp, erp, woo, 'creation')
    for row in rows:
        ec = row['ecommerce_id']
        product, variation, code = fixture.sql(
            'SELECT external_product_id, external_variation_id, erp_item_code FROM public.ecommerce WHERE nocopk=%s', ec)[0]
        expect(product and variation and code, f'identities of {row["name"]}')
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
        represented = dict(fixture.sql(
            "SELECT external_order_id||':'||line_id, quantity::int FROM public.mp_commerce_reservations "
            'WHERE ecommerce_id=%s', row['ecommerce_id']))
        products.append({'woo_id': int(row['woo_variation']), 'parent_woo_id': int(row['woo_product']),
                         'sku': row['sku'], 'source_key': key,
                         'available': int(available.get(row['ecommerce_id'], 0)), 'represented': represented})
    receipt = woo_stock({'revision': 1000 + revision, 'products': products})
    expect(receipt['status'] == 'published', f'stock publication {receipt}')
    return {r['woo_id']: r for r in receipt['products']}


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
                                   if int(r['woo_variation']) == line['variation_id']),
              'erp_item_code': next(r['erp_item'] for r in rows.values()
                                    if int(r['woo_variation']) == line['variation_id'])}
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

    def publish(revision):
        return publish_stock(fixture, lambda body: bridge('POST', '/wp-json/rootedops/v1/inventory', body),
                             rows, revision)

    def create(wanted):
        return bridge('POST', '/wp-json/wc/v3/orders', {'set_paid': True, 'payment_method': 'bacs', 'line_items': [
            {'product_id': int(r['woo_product']), 'variation_id': int(r['woo_variation']), 'quantity': q}
            for r, q in wanted if q]})

    # The read-only lookup checkout tax uses: each variation resolves to its own Item, never the parent's.
    query = urlencode({'site_key': SITE, 'products': json.dumps([r['woo_variation'] for r in rows.values()])})
    found = erp_call(None, 'token synthetic-native-woo-key:synthetic-native-woo-secret',
                     '/api/method/rootedops_commerce.item_tax_review.checkout_products?' + query)['message']['products']
    for row in rows.values():
        mapping = found[str(row['woo_variation'])] or {}
        expect((mapping.get('item'), mapping.get('sku'), mapping.get('product_id'))
               == (row['erp_item'], row['sku'], int(row['woo_product'])), f'checkout identity of {row["name"]}: {mapping}')
    package_to_order(fixture, rows, {'publish': publish, 'create': create})
    retired = retirement(fixture, bridge)
    parents = {name: bridge('GET', f'/wp-json/wc/v3/products/{rows[name]["woo_product"]}')
               for name in ('Reishi bag 2.5', 'Oyster culture', 'Lions Mane culture')}
    args.facts.write_text(json.dumps({'bags': parents['Reishi bag 2.5']['permalink'],
                                      'culture': parents['Oyster culture']['permalink'],
                                      'functional': parents['Lions Mane culture']['permalink'],
                                      'out_of_stock_variation': int(rows['Lions Mane culture']['woo_variation']),
                                      'retired_product': retired}))
    print('PRODUCT_FAMILY_E2E=ok')


if __name__ == '__main__':
    main()
