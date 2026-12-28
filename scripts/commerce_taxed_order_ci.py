#!/usr/bin/env python3
"""Taxable variation order, booked in ERPNext and refunded (RootedOps #238, disposable CI only).

Every step is the maintained one: the checkout tax service verifies a real WooCommerce Store API
checkout through the jurisdiction plugin, the signed order goes through the inbox into MushroomProcess
and ERPNext, an operator records the cash received, and the cash worker posts the invoice and payment.
The tax rate, destination, goods and money are synthetic. Cash is used because it needs no processor.

The refund has no automatic posting: WooCommerce records it, the order is held for review, and the
credit note and refund payment are entered in ERPNext as the accountant would.

Run only from scripts/commerce_woo_webhook_ci.sh, after scripts/commerce_product_family_ci.py.
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
from datetime import datetime, timezone
from decimal import Decimal
from http.cookiejar import CookieJar
from pathlib import Path
import subprocess
import sys
import time
import traceback
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
sys.path.insert(0, str(ROOT / 'scripts'))
import cash_orders
import checkout_tax
import inbox as inbox_module
from catalog_tax import WOO_TAX, apply_woo_change
from checkout_tax import KEY_ENV
from destination_jurisdiction import address_identity, policy_digest
from commerce_catalog_requests import Database
from commerce_product_family_ci import (PRICE_LIST, SITE, Fixture, bridge, erp_call, expect, publish_stock)

ERP_SITE = 'erp-test.danks.store'
ERP_TOKEN = 'token synthetic-native-woo-key:synthetic-native-woo-secret'
WEBHOOK_SECRET = 'synthetic-native-taxed-webhook-secret'
EVIDENCE = {KEY_ENV: 'synthetic-native-checkout-evidence-key-0001',
            'COMMERCE_CHANNEL_TAX_EVIDENCE_KEY': 'synthetic-native-channel-evidence-key-0001',
            'COMMERCE_CASH_EVIDENCE_KEY': 'synthetic-native-cash-evidence-key-000001'}
SERVICE_TOKEN = 'n' * 45
SHIPPING_ITEM = 'CIF-SHIPPING'
ADDRESS = {'country': 'US', 'state': 'CO', 'postcode': '80000', 'city': 'Fixture', 'address_1': '12 Fixture Road',
           'address_2': ''}
CONTACT = {'first_name': 'Synthetic', 'last_name': 'Buyer', 'email': 'buyer@example.invalid'}


def bench(*arguments):
    run = subprocess.run(['docker', 'exec', '-w', '/home/frappe/frappe-bench', 'commerce-erp-http', 'bench', '--site',
                          ERP_SITE, *arguments], capture_output=True, text=True)
    if run.returncode:
        raise AssertionError(f'bench {arguments[0]} failed: {run.stdout[-2000:]}\n{run.stderr[-3000:]}')
    return run.stdout


def erp_fixture(method, **kwargs):
    out = bench('execute', f'rootedops_commerce.tests.order_http_fixture.{method}', '--kwargs', repr(kwargs))
    return json.loads(next(line for line in reversed(out.splitlines()) if line.startswith('{')))


def wp(code):
    run = subprocess.run([os.environ['COMMERCE_WP_CLI'], 'eval', code], capture_output=True, text=True)
    if run.returncode:
        raise AssertionError(f'wp eval failed: {run.stderr[-2000:]}')
    return run.stdout.strip()


def store_setup():
    """One taxable destination rate, one flat shipping method and cash for that method."""
    return json.loads(wp("""
        $before = array();
        foreach (array('woocommerce_calc_taxes', 'woocommerce_tax_based_on', 'woocommerce_prices_include_tax',
            'woocommerce_tax_round_at_subtotal', 'woocommerce_default_country', 'woocommerce_cod_settings') as $name) {
            $before[$name] = get_option($name, null);
        }
        update_option('woocommerce_calc_taxes', 'yes');
        update_option('woocommerce_tax_based_on', 'shipping');
        update_option('woocommerce_prices_include_tax', 'no');
        update_option('woocommerce_tax_round_at_subtotal', 'no');
        update_option('woocommerce_default_country', 'US:CO');
        global $wpdb;
        $wpdb->query("DELETE FROM {$wpdb->prefix}woocommerce_tax_rates");
        WC_Cache_Helper::invalidate_cache_group('taxes');
        $rate = WC_Tax::_insert_tax_rate(array('tax_rate_country' => 'US', 'tax_rate_state' => 'CO',
            'tax_rate' => '5.0000', 'tax_rate_name' => 'Synthetic Tax', 'tax_rate_priority' => 1,
            'tax_rate_compound' => 0, 'tax_rate_shipping' => 1, 'tax_rate_order' => 0, 'tax_rate_class' => ''));
        $zone = new WC_Shipping_Zone();
        $zone->set_zone_name('Synthetic zone');
        $zone->add_location('US:CO', 'state');
        $zone->save();
        $instance = $zone->add_shipping_method('flat_rate');
        update_option("woocommerce_flat_rate_{$instance}_settings", array('title' => 'Flat', 'tax_status' => 'taxable', 'cost' => '4.00'));
        update_option('woocommerce_cod_settings', array('enabled' => 'yes', 'title' => 'Cash',
            'enable_for_methods' => array("flat_rate:{$instance}"), 'enable_for_virtual' => 'no'));
        WC_Cache_Helper::get_transient_version('shipping', true);
        echo wp_json_encode(array('rate' => (string) $rate, 'instance' => (int) $instance,
            'zone' => (int) $zone->get_id(), 'before' => $before));
    """))


def store_restore(store):
    """Leave no shipping zone, tax rate or setting behind for the checks that follow in the same store."""
    saved = base64.b64encode(json.dumps(store).encode()).decode()
    wp(f"""
        $store = json_decode(base64_decode('{saved}'), true);
        WC_Shipping_Zones::delete_zone($store['zone']);
        WC_Tax::_delete_tax_rate($store['rate']);
        foreach ($store['before'] as $name => $value) {{
            $value === null ? delete_option($name) : update_option($name, $value);
        }}
        WC_Cache_Helper::get_transient_version('shipping', true);
    """)


def site_settings(values):
    for key, value in values.items():
        bench('set-config', '--parse', key, repr(value))
    time.sleep(65)  # The running ERPNext server keeps its site settings for up to a minute.


class StoreSession:
    """A shopper's WooCommerce Store API session."""

    def __init__(self, origin='http://127.0.0.1:8100'):
        self.origin = origin
        self.open = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar())).open
        self.headers = {}

    def call(self, path, body=None):
        request = Request(f'{self.origin}/?rest_route=/wc/store/v1/{path}',
                          data=None if body is None else json.dumps(body).encode(),
                          headers={'Content-Type': 'application/json', **self.headers})
        try:
            with self.open(request, timeout=120) as response:
                for name in ('Cart-Token', 'Nonce'):
                    if response.headers.get(name):
                        self.headers[name] = response.headers[name]
                return json.load(response)
        except HTTPError as error:
            raise AssertionError(f'store {path} -> {error.code}: {error.read()[:900]!r}') from None


def wait_for(url, headers):
    for _ in range(60):
        try:
            with urlopen(Request(url, headers=headers), timeout=5):
                return
        except HTTPError:
            return
        except (URLError, OSError):
            time.sleep(1)
    raise AssertionError(f'{url} did not start')


def explain_verification(recorded, config):
    """The service answers a refusal with a code only. Repeat the last request here to show why."""
    if not recorded.exists():
        return
    try:
        checkout_tax.issue(recorded.read_bytes(), config, os.environ[KEY_ENV], int(time.time()))
    except Exception:
        print(recorded.read_text()[:3000])
        traceback.print_exc()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--facts', required=True, type=Path)
    parser.add_argument('--private', required=True, type=Path, help='directory shared with WordPress')
    args = parser.parse_args(argv)
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('COMMERCE_STAGING_ONLY') != '1':
        raise SystemExit('Disposable CI only')
    os.environ.update(EVIDENCE)
    rows = json.loads(args.facts.read_text())['rows']
    bag, culture = rows['Reishi bag 2.5'], rows['Oyster culture']
    fixture = Fixture(Database(''))
    store = store_setup()
    method = f'flat_rate:{store["instance"]}'
    today = datetime.now(timezone.utc).date().isoformat()
    year = today[:4]
    dates = dict(valid_from=f'{year}-01-01', valid_through=f'{year}-12-31')

    accounts = erp_fixture('setup_taxed_cash', shipping_item=SHIPPING_ITEM)
    rate = dict(level='state', authority='Synthetic State', jurisdiction_id='synthetic-state',
                account_head=accounts['tax'], rate_percent='5')
    classes = {bag['erp_item']: 'cultivation_supply', culture['erp_item']: 'other_reviewed', SHIPPING_ITEM: 'shipping'}
    rule = dict(**dates, evidence_id='synthetic-jurisdiction', rounding='line', shipping_methods=[method],
                freight_review_reference='synthetic-freight-review', source_references=['synthetic-source'],
                retail_delivery_fee=dict(disposition='not_due', review_reference='synthetic-fee-review'),
                rates={store['rate']: rate},
                classes={name: {'rate_ids': [store['rate']]} for name in set(classes.values())})
    policy = dict(**dates, version=2, prepayment_required=True, enabled=True, site_key=SITE, policy_id='ci-tax-v1',
                  merchant_id='ci-merchant', address_basis='shipping', shipping_item=SHIPPING_ITEM,
                  item_classes=classes, destinations={address_identity(ADDRESS)[1]: rule}, approved_coupons=[])
    mappings = {r['woo_variation']: dict(sku=r['sku'], ecommerce_id=r['ecommerce_id'], erp_item_code=r['erp_item'],
                                         product_id=int(r['woo_product'])) for r in (bag, culture)}

    routine = dict(**dates, enabled=True, version=1, policy_id='ci-routine-v1', erp_site=ERP_SITE, site_key=SITE,
                   company='Native Woo Fixture', selling_price_list=PRICE_LIST, guest_customer='Native Woo Guest',
                   max_order_total='500.00', tax_policy_id=policy['policy_id'],
                   posting_date_basis='same_utc_checkout_and_paid_day',
                   cash=dict(enabled=True, review_reference='CI-CASH', cash_account=accounts['cash'],
                             max_order_total='500.00'))
    site_settings({
        'commerce_routine_order': routine, 'commerce_channel_tax_policy': policy,
        'commerce_tax_item_class_map': classes, 'commerce_order_shipping_item': SHIPPING_ITEM,
        'commerce_channel_tax_evidence_key': EVIDENCE['COMMERCE_CHANNEL_TAX_EVIDENCE_KEY'],
        'commerce_checkout_tax_evidence_key': EVIDENCE[KEY_ENV],
        'commerce_cash_accounting': {'enabled': True, 'evidence_hmac': EVIDENCE['COMMERCE_CASH_EVIDENCE_KEY']}})

    # The checkout tax service itself, behind local TLS because the plugin refuses a plain address.
    config = args.private / 'checkout-tax.json'
    config.write_text(json.dumps(dict(channel_tax_policy=policy, mappings=mappings)))
    config.chmod(0o600)
    services = [subprocess.Popen([sys.executable, str(ROOT / 'integrations/commerce/checkout_tax.py'),
                                  '--config', str(config), '--port', '8104'],
                                 env=dict(os.environ, COMMERCE_CHECKOUT_TAX_TOKEN=SERVICE_TOKEN)),
                subprocess.Popen([sys.executable, str(ROOT / 'scripts/commerce_tls_front_ci.py'),
                                  '--certificate', str(args.private / 'tax.pem'), '--key', str(args.private / 'tax.key'),
                                  '--listen', '8443', '--target', '8104', '--record', str(args.private / 'verify.json')])]
    plugin = Path(os.environ['COMMERCE_WP_ROOT']) / 'wordpress/wp-content/mu-plugins/ci-checkout-tax.php'
    settings = base64.b64encode(json.dumps({
        'url': 'https://127.0.0.1:8443/verify', 'token': SERVICE_TOKEN, 'site_key': SITE,
        'merchant_id': policy['merchant_id'], 'policy_sha256': policy_digest(policy), 'gateways': ['cod']}).encode()).decode()
    plugin.write_text("<?php\ndefine('ROOTEDOPS_CHECKOUT_TAX_REQUIRED', true);\n"
                      "add_filter('rootedops_checkout_tax_configuration', static function () {\n"
                      f"    return json_decode(base64_decode('{settings}'), true);\n}});\n")
    try:
        wait_for('http://127.0.0.1:8104/health', {'Authorization': 'Bearer ' + SERVICE_TOKEN})
        taxed_order(fixture, rows, bag, culture, policy, store, method, accounts, mappings)
    except AssertionError:
        explain_verification(args.private / 'verify.json', dict(channel_tax_policy=policy, mappings=mappings))
        raise
    finally:
        plugin.unlink()
        for service in services:
            service.terminate()
    store_restore(store)
    print('TAXED_ORDER_E2E=ok')


def taxed_order(fixture, rows, bag, culture, policy, store, method, accounts, mappings):
    mp = fixture.mp
    inventory = inbox_module.PostgresInventory(mp.connect)
    inbox = inbox_module.Inbox(mp.connect)
    stock_revision = [100]

    def publish():
        stock_revision[0] += 1
        return publish_stock(fixture, lambda body: bridge('POST', '/wp-json/rootedops/v1/inventory', body),
                             rows, stock_revision[0])

    def available():
        found = dict(fixture.sql('SELECT ecommerce_id, available_quantity::int FROM public.mp_commerce_inventory()'))
        return found[bag['ecommerce_id']], found[culture['ecommerce_id']]

    # The catalog worker creates a family parent as not taxable, and WooCommerce gives every variation its
    # parent's tax status. Without dynamic Colorado tax, which makes the cart taxable, the reviewed tax
    # projection has to reach the parent.
    def path(parent, item):
        return f'/wp-json/wc/v3/products/{parent}/variations/{item}' if parent else f'/wp-json/wc/v3/products/{item}'

    def read(parent, item):
        return dict(bridge('GET', path(parent, item)), parent_id=parent)

    for row in (bag, culture):
        parent, child = str(row['woo_product']), str(row['woo_variation'])
        bridge('PUT', path(parent, child), {'tax_status': 'taxable'})
        found = read(parent, child)
        expect(found['tax_status'] == 'none', 'a write to the variation does not change its tax status')
        change = dict(id=child, parent_id=parent, sku=row['sku'], after=dict(WOO_TAX),
                      before={key: found[key] for key in WOO_TAX})
        expect(apply_woo_change(change, read, lambda p, i, data: bridge('PUT', path(p, i), data)) == 'verified',
               'the reviewed projection made the variation taxable')

    publish()
    start = available()
    expect(start[0] >= 1 and start[1] >= 1, f'the scenario needs stock: {start}')

    # A real shopper checkout. The plugin asks the tax service before the order may be paid.
    shopper = StoreSession()
    shopper.call('cart')
    for row in (bag, culture):
        shopper.call('cart/add-item', {'id': int(row['woo_variation']), 'quantity': 1})
    buyer = {'first_name': 'Synthetic', 'last_name': 'Buyer', **ADDRESS}
    shopper.call('cart/update-customer', {'shipping_address': buyer, 'billing_address': {**CONTACT, **ADDRESS}})
    cart = shopper.call('cart')
    chosen = next(rate for package in cart['shipping_rates'] for rate in package['shipping_rates']
                  if rate['rate_id'] == method)
    shopper.call('cart/select-shipping-rate', {'package_id': 0, 'rate_id': chosen['rate_id']})
    # The Blocks checkout page reads the checkout before it places the order. That creates the draft order,
    # and only a draft that was saved before has the modification time that the tax verification records.
    shopper.call('checkout')
    placed = shopper.call('checkout', {'payment_method': 'cod', 'billing_address': {**CONTACT, **ADDRESS},
                                       'shipping_address': buyer})
    order = bridge('GET', f'/wp-json/wc/v3/orders/{placed["order_id"]}')
    total, tax = Decimal(order['total']), Decimal(order['total_tax'])
    net = sum(Decimal(line['total']) for line in order['line_items'])
    expect((order['status'], order['created_via']) == ('processing', 'store-api'), f'checkout {order["status"]}')
    expect(tax == ((net + Decimal('4.00')) * Decimal('0.05')).quantize(Decimal('.01')) and total == net + 4 + tax,
           f'Woo tax {tax} on {net} and 4.00 shipping, total {total}')
    expect(any(m['key'] == 'rootedops_checkout_tax_v1' for m in order['meta_data']), 'the checkout proof is stored')
    print(f'TAXED checkout: order {order["id"]} total {total} tax {tax}')

    target = inbox_module.ReviewedERP(
        f'https://{ERP_SITE}', ERP_TOKEN, {},
        lambda url, authorization, verb, body: erp_call(None, ERP_TOKEN, url.replace(f'https://{ERP_SITE}', ''),
                                                        verb, body),
        mapping_policy=dict(company='Native Woo Fixture', currency='USD', selling_price_list=PRICE_LIST,
                            guest_customer='Native Woo Guest', shipping_item=SHIPPING_ITEM, routine=True))
    worker = {SITE: dict(pilot_items={m['erp_item_code'] for m in mappings.values()}, mappings=mappings,
                         gateways={'cod': 'cash', '': 'manual_unpaid'}, reviewed_mapping=True,
                         cash_receipt_pilot=True, production=True, channel_tax_policy=policy)}

    def deliver(snapshot):
        raw = json.dumps(snapshot).encode()
        signature = base64.b64encode(hmac.digest(WEBHOOK_SECRET.encode(), raw, 'sha256')).decode()
        inbox.receive(raw, signature, secrets=[WEBHOOK_SECRET], site=SITE, unpaid_pilot=True)
        key = ('woocommerce', SITE, str(snapshot['id']))
        while inbox_module.deliver_one(inbox, inventory, target, site=SITE, order_id=key[2], pilot_configs=worker):
            pass
        return inbox.order_status(key)

    receipts = deliver(order)
    expect(all(r['state'] == 'done' for r in receipts), f'delivery {[(r["state"], r["last_error"]) for r in receipts]}')
    expect(available() == (start[0] - 1, start[1] - 1), f'held stock {available()} from {start}')
    sales_order = fixture.one('SELECT sales_order FROM public.mp_commerce_erp_links WHERE external_order_id=%s',
                              str(order['id']))

    def document(doctype, name):
        return erp_call(None, ERP_TOKEN, f'/api/resource/{quote(doctype)}/{quote(name)}')['data']

    staged = document('Sales Order', sales_order)
    expect((staged['docstatus'], Decimal(str(staged['grand_total']))) == (0, total), 'an unpaid draft of the same total')

    # The operator records the money received; the cash worker posts it.
    receipt = fixture.rpc('mp_commerce_record_cash', provider='woocommerce', site_key=SITE,
                          external_order_id=str(order['id']), operator='ci-operator', cash_received=True,
                          amount=str(total), currency='USD')
    expect(receipt['status'] == 'cash_received', f'receipt {receipt}')

    def woo_cash(path, body):
        return bridge('POST', '/wp-json/rootedops/v1' + path, body)

    cash = cash_orders.load_policy(dict(
        routine_order_policy=dict(policy_id='ci-routine-v1', cash=dict(
            enabled=True, review_reference='CI-CASH', deferred_methods=['pickup_location:0'])),
        cash_orders_enabled=True, woo_origin='https://woo.example.test', channel_tax_policy=policy))
    outcomes = cash_orders.post_receipts(inventory, target, SITE, cash, EVIDENCE['COMMERCE_CASH_EVIDENCE_KEY'], woo_cash)
    expect([o['cash'] for o in outcomes] == ['accounted'], f'cash posting {outcomes}')
    references = fixture.one('SELECT erp_references FROM public.mp_commerce_cash_receipts WHERE external_order_id=%s',
                             str(order['id']))
    invoice = document('Sales Invoice', references['sales_invoice'])
    payment = document('Payment Entry', references['payment_entry'])
    expect((invoice['docstatus'], Decimal(str(invoice['grand_total'])), Decimal(str(invoice['total_taxes_and_charges'])),
            Decimal(str(invoice['outstanding_amount']))) == (1, total, tax, 0),
           f'invoice {invoice["grand_total"]} tax {invoice["total_taxes_and_charges"]} due {invoice["outstanding_amount"]}')
    expect({row['item_code']: int(row['qty']) for row in invoice['items']}
           == {bag['erp_item']: 1, culture['erp_item']: 1, SHIPPING_ITEM: 1}, 'exact variation Items are invoiced')
    expect([(row['account_head'], Decimal(str(row['tax_amount']))) for row in invoice['taxes']]
           == [(accounts['tax'], tax)], f'tax liability {invoice["taxes"]}')
    expect((payment['docstatus'], payment['paid_to'], Decimal(str(payment['received_amount'])))
           == (1, accounts['cash'], total), 'payment to the reviewed cash account')
    books = erp_fixture('ledger', accounts=[accounts['tax'], accounts['cash']])
    expect((Decimal(books[accounts['tax']]), Decimal(books[accounts['cash']])) == (-tax, total), f'ledger {books}')
    print(f'TAXED booked: {references}')
    # Repeating the worker posts nothing again.
    expect(cash_orders.post_receipts(inventory, target, SITE, cash, EVIDENCE['COMMERCE_CASH_EVIDENCE_KEY'],
                                     woo_cash) == [], 'an accounted receipt is not posted twice')

    # Refund of the culture line, with its tax.
    line = next(l for l in order['line_items'] if l['variation_id'] == int(culture['woo_variation']))
    returned = Decimal(line['total']) + Decimal(line['total_tax'])
    time.sleep(1.1)  # Woo orders revisions by whole seconds.
    bridge('POST', f'/wp-json/wc/v3/orders/{order["id"]}/refunds', {
        'amount': str(returned), 'api_refund': False, 'api_restock': False, 'line_items': [{
            'id': line['id'], 'quantity': 1, 'refund_total': line['total'],
            'refund_tax': [{'id': int(store['rate']), 'refund_total': line['total_tax']}]}]})
    refunded = bridge('GET', f'/wp-json/wc/v3/orders/{order["id"]}')
    states = {(r['state'], r['last_error']) for r in deliver(refunded)}
    expect(any(error == 'routine_exception_review' for _, error in states), f'a refund is held for review: {states}')
    credit = erp_fixture('refund_line', invoice=invoice['name'], item=culture['erp_item'],
                         tax=line['total_tax'], cash_account=accounts['cash'])
    note = document('Sales Invoice', credit['credit_note'])
    refund = document('Payment Entry', credit['payment'])
    expect((note['docstatus'], note['is_return'], note['return_against'], Decimal(str(note['grand_total'])),
            Decimal(str(note['total_taxes_and_charges'])))
           == (1, 1, invoice['name'], -returned, -Decimal(line['total_tax'])), f'credit note {note["grand_total"]}')
    expect((refund['docstatus'], refund['payment_type'], Decimal(str(refund['paid_amount']))) == (1, 'Pay', returned),
           'refund payment')
    books = erp_fixture('ledger', accounts=[accounts['tax'], accounts['cash']])
    expect((Decimal(books[accounts['tax']]), Decimal(books[accounts['cash']]))
           == (-(tax - Decimal(line['total_tax'])), total - returned), f'ledger after refund {books}')
    print(f'TAXED refunded: {credit} returned {returned}')


if __name__ == '__main__':
    main()
