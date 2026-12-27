#!/usr/bin/env python3
"""Real-browser check of the native variable product pages built by commerce_product_family_ci.py.

Disposable CI only. Uses the production storefront theme: choose options, see variation price and
availability, confirm that combinations which were never enrolled cannot be chosen, and put two
different variations in one cart. Saves screenshots for review.
"""
import argparse
import json
from pathlib import Path
import sys
import traceback

from playwright.sync_api import expect, sync_playwright

BASE = 'http://127.0.0.1:8100'


def options(page, attribute):
    return [value for value in page.locator(f'select[name="attribute_{attribute}"] option').evaluate_all(
        "rows => rows.filter(r => r.value && !r.disabled).map(r => r.value)")]


def choose(page, **values):
    for attribute, value in values.items():
        page.select_option(f'select[name="attribute_{attribute}"]', value)


def add_to_cart(page):
    button = page.locator('form.variations_form button.single_add_to_cart_button')
    assert 'disabled' not in (button.get_attribute('class') or ''), 'purchase is disabled'
    with page.expect_navigation():
        button.click()


def unavailable(page):
    availability = page.locator('.woocommerce-variation-availability')
    expect(availability).to_be_visible()
    expect(availability).to_contain_text('Out of stock')
    page.wait_for_function('!window.jQuery || !jQuery(".single_variation").is(":animated")')
    button = page.locator('form.variations_form button.single_add_to_cart_button')
    assert 'disabled' in (button.get_attribute('class') or ''), 'an out-of-stock variation can be bought'


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--facts', required=True, type=Path)
    parser.add_argument('--screenshots', required=True, type=Path)
    args = parser.parse_args()
    facts = json.loads(args.facts.read_text())
    args.screenshots.mkdir(parents=True, exist_ok=True)
    price = '.woocommerce-variation-price'
    with sync_playwright() as play:
        browser = play.chromium.launch()
        page = browser.new_page(viewport={'width': 1200, 'height': 1000})
        page.set_default_timeout(30000)
        try:
            page.goto(facts['culture'])
            assert sorted(options(page, 'strain')) == ['Synthetic Blue Oyster'], options(page, 'strain')
            page.goto(facts['functional'])
            choose(page, strain='Synthetic Lions Mane')
            unavailable(page)
            page.screenshot(path=args.screenshots / 'functional-culture-out-of-stock.png', full_page=True)

            page.goto(facts['bags'])
            assert sorted(options(page, 'strain')) == ['Synthetic Reishi', 'Synthetic Turkey Tail']
            choose(page, strain='Synthetic Turkey Tail')
            page.wait_for_timeout(500)
            assert options(page, 'weight') == ['5 lb'], f'invented combination: {options(page, "weight")}'
            choose(page, weight='5 lb')
            expect(page.locator(price)).to_contain_text('31.00')
            unavailable(page)
            page.screenshot(path=args.screenshots / 'grow-bag-turkey-out-of-stock.png', full_page=True)
            page.locator('a.reset_variations').click()
            choose(page, strain='Synthetic Reishi')
            page.wait_for_timeout(500)
            assert sorted(options(page, 'weight')) == ['2.5 lb', '5 lb']
            choose(page, weight='2.5 lb')
            expect(page.locator(price)).to_contain_text('20.00')
            page.screenshot(path=args.screenshots / 'grow-bag-reishi-selected.png', full_page=True)
            add_to_cart(page)

            page.goto(facts['culture'])
            choose(page, strain='Synthetic Blue Oyster')
            # WooCommerce shows no separate variation price when every variation costs the same.
            expect(page.locator('body')).to_contain_text('15.00')
            page.fill('form.variations_form input.qty', '2')
            add_to_cart(page)

            cart = page.request.get(BASE + '/?rest_route=/wc/store/v1/cart').json()
            chosen = {(i['name'], i['quantity'], tuple(v['value'] for v in i['variation'])) for i in cart['items']}
            assert {(q, v) for _, q, v in chosen} == {
                (1, ('Synthetic Reishi', '2.5 lb')), (2, ('Synthetic Blue Oyster',))}, chosen
            # Each line carries its own variation's price, in minor units.
            assert sorted(i['prices']['price'] for i in cart['items']) == ['1500', '2000'], cart['items']

            # The greyed button is not the control: the store itself refuses an out-of-stock variation.
            nonce = page.request.get(BASE + '/?rest_route=/wc/store/v1/cart').headers['nonce']
            refused = page.request.post(BASE + '/?rest_route=/wc/store/v1/cart/add-item', headers={'Nonce': nonce},
                                        data={'id': facts['out_of_stock_variation'], 'quantity': 1})
            assert refused.status == 400 and 'stock' in refused.text().lower(), (refused.status, refused.text()[:500])

            # A retired listing is Private: a shopper can neither buy it nor open it.
            refused = page.request.post(BASE + '/?rest_route=/wc/store/v1/cart/add-item', headers={'Nonce': nonce},
                                        data={'id': facts['retired_product'], 'quantity': 1})
            assert refused.status >= 400, (refused.status, refused.text()[:500])
            cart = page.request.get(BASE + '/?rest_route=/wc/store/v1/cart').json()
            assert facts['retired_product'] not in [item['id'] for item in cart['items']], cart['items']
            assert page.goto(f'{BASE}/?p={facts["retired_product"]}').status == 404, 'retired listing still opens'
        except Exception:
            # Report first: a stuck page can make the evidence capture fail and hide the cause.
            traceback.print_exc()
            print('failed at', page.url, file=sys.stderr, flush=True)
            try:
                (args.screenshots / 'failure.html').write_text(page.content())
                page.screenshot(path=args.screenshots / 'failure.png', timeout=15000)
            except Exception as capture:
                print('evidence capture failed:', capture, file=sys.stderr)
            raise
        finally:
            browser.close()
    print('PRODUCT_FAMILY_BROWSER=ok')


if __name__ == '__main__':
    main()
