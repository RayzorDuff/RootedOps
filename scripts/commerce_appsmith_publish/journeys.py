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


def submit(app, title, price, shared_visibility=False):
    app.fill('inpPubTitle', title)
    app.choose('selPubItemGroup', 'Native Fixture Items')
    app.fill('inpPubShort', f'{title} for the browser check')
    app.fill('inpPubFull', f'{title} full description')
    app.fill('inpPubPrice', price)
    if shared_visibility:  # a family decides it for all its variations
        expect(app.w('selPubVisibility')).to_contain_text('Visible: shop and search')
    else:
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
    # New Product reads three ERPNext lists after clearing the form.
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
    submit(app, 'E2E Turkey Tail bag 2.5', '14.25', shared_visibility=True)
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


def family_two_strains(ctx):
    """Create a gourmet culture family, add two strains with the one product form, then stock and edits."""
    db = ctx.db
    published = json.loads((ctx.out / 'published.json').read_text())
    app = ctx.app('manager')
    app.open(MAPPING)
    app.open_families()
    app.choose('selFamily', 'New product family')
    expect(app.w('inpFamilyTitle').locator('input, textarea').first).to_have_value('')
    app.fill('inpFamilyTitle', 'E2E Gourmet Cultures')
    app.fill('inpFamilyShort', 'Gourmet liquid cultures')
    app.fill('inpFamilyFull', 'Lawful gourmet mushroom cultures')
    app.choose('selFamilyVisibility', 'Visible: shop and search')
    app.click('btnFamilySave')
    db.wait("SELECT count(*) FROM public.mp_product_families WHERE title='E2E Gourmet Cultures'", want=1)
    app.text('txtFamilyStatus', 'E2E Gourmet Cultures')
    app.click('btnFamilyApprove')
    db.wait("SELECT state FROM public.mp_product_families WHERE title='E2E Gourmet Cultures'", want='approved')
    app.shot('family-approved')

    family = []
    before = db.one('SELECT count(*) FROM public.mp_catalog_publish_authorizations')
    for number, (strain, price, stock) in enumerate((('E2E Reishi', '15.00', 1), ('E2E Turkey Tail', '16.50', 0)), 1):
        app.open(MAPPING)
        app.open_families()
        app.choose('selFamily', 'E2E Gourmet Cultures')
        app.click('btnFamilyNewVariation')
        app.text('txtPubFamily', 'Adds a variation to E2E Gourmet Cultures')
        app.settle()
        app.choose('selPubItem', 'E2E LC syringe')
        app.choose('selPubStrain', strain)
        app.choose('selPubStatus', 'Products only')
        submit(app, f'{strain} liquid culture', price, shared_visibility=True)
        db.wait('SELECT count(*) FROM public.mp_catalog_publish_authorizations', want=before + number)
        ec = db.one('SELECT ecommerce_id FROM public.mp_catalog_publish_authorizations ORDER BY seq DESC LIMIT 1')
        finish(db, ec, 'available' if stock else 'active_no_stock')
        family.append({'ecommerce_id': ec, 'price': price, 'stock': stock})

    ids = [row['ecommerce_id'] for row in family]
    # Later stock runs must leave the verified content alone.
    verified = ("SELECT count(*) FROM public.mp_catalog_mappings WHERE ecommerce_id = ANY(%s) "
                "AND editorial_drift_status='in_sync' AND editorial_verified_fields IS NOT NULL")
    db.wait(verified, ids, want=2)
    seen = db.one('SELECT max(last_synced_at) FROM public.mp_catalog_mappings WHERE ecommerce_id = ANY(%s)', ids)
    db.wait('SELECT count(*) FROM public.mp_catalog_mappings WHERE ecommerce_id = ANY(%s) AND last_synced_at > %s',
            ids, seen, want=2)
    assert db.one(verified, ids) == 2, 'a stock publication reported drift'
    app.open(MAPPING)
    app.row('tblCatalogMappings', 'E2E LC syringe', 'Turkey')
    app.text('txtPubReadiness', 'Out of stock: WooCommerce confirmed zero stock')
    app.shot('variations-published')
    published['family'] = family
    (ctx.out / 'published.json').write_text(json.dumps(published))


JOURNEYS = {'publish_to_store': publish_to_store, 'family_two_strains': family_two_strains}
