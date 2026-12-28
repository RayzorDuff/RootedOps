"""Publish & Activate through the real application against a disposable store and ERPNext (RootedOps #238).

Loaded by the MushroomProcess browser harness through E2E_EXTRA. The catalog worker and stock publisher run on
the runner (worker.py); this journey only does what an operator does, then records what worker.py verifies.
"""
import json
import time

from playwright.sync_api import expect

MAPPING = 'Inventory - Commerce Mapping'
LATEST = ("SELECT state || '/' || coalesce(outcome, '') FROM public.mp_catalog_publish_authorizations "
          'WHERE ecommerce_id=%s ORDER BY authorized_at DESC LIMIT 1')
DETAIL = ("SELECT concat_ws(' | ', state, stage, message, decisions::text) FROM public.mp_catalog_publish_authorizations "
          'WHERE ecommerce_id=%s ORDER BY authorized_at DESC LIMIT 1')


def finish(db, ec, outcome, seconds=420):
    deadline = time.monotonic() + seconds
    while True:
        got = db.one(LATEST, ec)
        if got == f'completed/{outcome}':
            return
        state = (got or '').split('/')[0]
        if state in ('failed', 'needs_decision', 'expired', 'cancelled', 'completed') or time.monotonic() > deadline:
            raise AssertionError(f'publication of mapping {ec}: expected completed/{outcome}: {db.one(DETAIL, ec)}')
        time.sleep(3)


def submit(app, title, price):
    app.fill('inpPubTitle', title)
    app.choose('selPubItemGroup', 'Native Fixture Items')
    app.fill('inpPubShort', f'{title} for the browser check')
    app.fill('inpPubFull', f'{title} full description')
    app.fill('inpPubPrice', price)
    app.choose('selPubVisibility', 'Visible: shop and search')
    app.choose('selPubTax', 'Cultivation supplies')
    app.check('chkPubApprove')
    button = app.w('btnPublishActivate').locator('button')
    try:
        expect(button).to_be_enabled()
    except AssertionError:
        raise AssertionError('Publish & Activate stays disabled: ' + app.w('txtPubIssue').inner_text()) from None
    app.shot('ready')
    app.click('btnPublishActivate')


def publish_to_store(ctx):
    """A new simple product with stock, then an enrolled variation without stock."""
    db = ctx.db
    authorizations = 'SELECT count(*) FROM public.mp_catalog_publish_authorizations'
    app = ctx.app('manager')
    app.open(MAPPING)
    app.click('btnPubNewProduct')
    app.text('txtPublishHeading', 'New product')
    # New Product reads three ERPNext lists and only then clears the form; an earlier choice would be cleared.
    app.settle()
    app.choose('selPubItem', 'E2E grow bag 5 lb')
    app.choose('selPubStrain', 'E2E Blue Oyster')
    app.choose('selPubStatus', 'Products only')
    submit(app, 'E2E Oyster bag', '27.50')
    db.wait(authorizations, want=1)
    simple = db.one('SELECT ecommerce_id FROM public.mp_catalog_publish_authorizations')
    finish(db, simple, 'available')
    app.open(MAPPING)
    app.row('tblCatalogMappings', 'Blue Oyster', 'E2E grow bag 5')
    app.text('txtPubProgress', 'Completed')
    app.text('txtPubReadiness', 'Customers can buy this product (1 in stock')
    app.shot('simple-available')

    variation = db.one("SELECT nocopk FROM public.ecommerce WHERE external_sku='E2E-LIVE-TT25'")
    app.row('tblCatalogMappings', 'Turkey', '2.5')
    app.text('txtPublishHeading', f'Mapping #{variation}')
    submit(app, 'E2E Turkey Tail bag 2.5', '14.25')
    db.wait(authorizations, want=2)
    finish(db, variation, 'active_no_stock')
    app.open(MAPPING)
    app.row('tblCatalogMappings', 'Turkey', '2.5')
    app.text('txtPubProgress', 'Completed')
    app.text('txtPubReadiness', 'Customers cannot buy this product yet')
    app.shot('variation-active-no-stock')
    (ctx.out / 'published.json').write_text(json.dumps({
        'simple': {'ecommerce_id': simple, 'price': '27.50', 'stock': 1},
        'variation': {'ecommerce_id': variation, 'price': '14.25', 'stock': 0, 'family_key': 'e2e-live-bags'}}))


JOURNEYS = {'publish_to_store': publish_to_store}
