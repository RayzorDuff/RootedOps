"""Retry committed MP dispatches independently and publish reservation-aware stock."""
import json
import os
from shipment_reconciliation import reconcile_shipment


def woo_request(origin, authorization, method, path, payload=None, destination=None):
    """POST to the installed Woo projection. A host-declared isolated destination (isolated_target.resolve)
    replaces the production allow-list with its single declared .test shop and private CA."""
    import subprocess
    isolated = destination is not None and getattr(destination, 'isolated', False)
    if isolated:
        if origin != destination.woo_origin:
            raise ValueError('Exact declared isolated Woo origin required')
    elif origin not in ('https://shop-test.danks.store', 'https://danks.store', 'https://dankmushrooms.net'):
        raise ValueError('Exact installed Woo origin required')
    if any(ord(c) < 32 for c in authorization):
        raise ValueError('Invalid authorization header')
    argv = ['curl', '--disable', '--config', '-', '--silent', '--max-time', '60',
            '--proto', '=https', '--header', 'Content-Type: application/json', '-X', method]
    if isolated and destination.ca_file:
        argv += ['--cacert', destination.ca_file]
    if payload is not None:
        argv += ['--data-binary', json.dumps(payload)]
    argv += ['--write-out', '\n%{http_code}', origin + '/wp-json/rootedops/v1' + path]
    result = subprocess.run(argv, input='header = ' + json.dumps('Authorization: ' + authorization) + '\n',
                            text=True, capture_output=True)
    body, _, code = result.stdout.rpartition('\n')
    if result.returncode or code != '200':
        raise RuntimeError('Woo projection rejected or unavailable')
    return json.loads(body)


def deliver_dispatches(mp, erp, config, request=woo_request):
    """Use a session lock so two timers cannot project the same Woo movement together."""
    with mp.connect() as db:
        if not db.execute('SELECT pg_try_advisory_lock(520056)').fetchone()[0]:
            return []
        try:
            rows = db.execute("""SELECT d.provider,d.site_key,k.external_order_id,d.movement_reference,
                        d.target,k.tracking
                FROM public.mp_commerce_shipment_delivery d JOIN public.mp_commerce_packages k
                ON (d.provider,d.site_key,d.movement_reference)=(k.provider,k.site_key,k.reference)
                WHERE d.delivered_at IS NULL
                  -- ERPNext accepts the shipment of a cash order only after its payment is posted.
                  AND NOT (d.target='erp' AND EXISTS (SELECT 1 FROM public.mp_commerce_orders o
                    LEFT JOIN public.mp_commerce_erp_links l USING(provider,site_key,external_order_id)
                    WHERE (o.provider,o.site_key,o.external_order_id)=(k.provider,k.site_key,k.external_order_id)
                      AND o.snapshot->>'payment_processor'='cash' AND l.payment_entry IS NULL))
                ORDER BY d.attempts,k.created_at,d.target LIMIT 100""").fetchall()
            outcomes = []
            for provider, site, order_id, reference, target, tracking in rows:
                key = (provider, site, order_id)
                if site != config.get('site_key', 'danks.store'):
                    continue
                if config.get('mode', 'pilot') == 'pilot' and order_id != str(config['woo_order_id']):
                    continue
                try:
                    if target == 'erp':
                        reconcile_shipment(mp, erp, key, reference,
                                           os.environ['COMMERCE_SHIPMENT_EVIDENCE_KEY'], production=True)
                    else:
                        tracking = db.execute("""SELECT tracking FROM public.mp_commerce_packages
                            WHERE provider=%s AND site_key=%s AND reference=%s FOR UPDATE""",
                                              (provider, site, reference)).fetchone()[0]
                        lines = db.execute("""SELECT line_id,count(*) FROM public.mp_commerce_shipped_units
                            WHERE provider=%s AND site_key=%s AND movement_reference=%s
                            GROUP BY line_id ORDER BY line_id""", (provider, site, reference)).fetchall()
                        request(config['woo_origin'], os.environ['WOO_MP_AUTHORIZATION'], 'POST',
                                f'/orders/{order_id}/shipments', dict(reference=reference,
                                lines=[dict(line_id=line, quantity=qty) for line, qty in lines], tracking=tracking))
                    error = None
                except Exception:
                    error = 'target_error'
                db.execute("""UPDATE public.mp_commerce_shipment_delivery SET attempts=attempts+1,
                    last_error=%s,delivered_at=CASE WHEN %s::text IS NULL THEN now() ELSE NULL END
                    WHERE provider=%s AND site_key=%s AND movement_reference=%s AND target=%s""",
                           (error, error, provider, site, reference, target))
                db.commit()
                outcomes.append(dict(order_id=order_id, target=target, status=error or 'delivered'))
            return outcomes
        finally:
            db.execute('SELECT pg_advisory_unlock(520056)')


def _owned(mapping, site, provider, site_key, product_id, variation_id, sku, pool, owner, pools):
    """The Woo target of one mapping, or a refusal when MP describes another product or stock pool."""
    if (provider, site_key) != ('woocommerce', site):
        raise ValueError('Exact MP Woo mapping required')
    if owner is not True:
        raise ValueError('Woo publication requires the reviewed inventory pool owner')
    if pool in pools:
        raise ValueError('Multiple published Woo listings share physical inventory')
    pools.add(pool)
    simple = variation_id in (None, '', '0')
    if str(mapping['woo_id']) != str(product_id if simple else variation_id) or mapping['sku'] != sku:
        raise ValueError('Woo target identity differs from MP')
    return 0 if simple else int(product_id)


def _interface_snapshot(mp, mappings, site):
    from catalog_mapping import stock_call
    result = stock_call(mp, 'inventory', site, ecommerce_ids=[m['ecommerce_id'] for m in mappings])
    found, products, pools = {row['ecommerce_id']: row for row in result['products']}, [], set()
    if len(found) != len(result['products']):
        raise ValueError('Exact MP Woo mapping required')
    for mapping in mappings:
        row = found.get(mapping['ecommerce_id'])
        if not row:
            raise ValueError('Exact MP Woo mapping required')
        parent_id = _owned(mapping, site, row['provider'], row['site_key'], row['external_product_id'],
                           row['external_variation_id'], row['external_sku'], row['pool_key'], row['is_owner'], pools)
        products.append(dict(woo_id=int(mapping['woo_id']), parent_woo_id=parent_id, sku=mapping['sku'],
            source_key=mapping['source_key'], available=row['available'],
            represented={f'{order}:{line}': qty for order, line, qty in row['represented']}))
    return dict(revision=result['revision'], products=products)


def inventory_snapshot(mp, mappings, site):
    """Snapshot both free stock and the holds/shipments represented in each Woo line."""
    from catalog_mapping import stock_interface
    if stock_interface(mp):
        snapshot = _interface_snapshot(mp, mappings, site)
        if not snapshot['products']:
            raise ValueError('Explicit published Woo mappings required')
        return snapshot
    with mp.connect() as db:
        db.execute('SELECT pg_advisory_xact_lock(520052)')
        revision = db.execute("SELECT nextval('public.mp_commerce_inventory_revision')").fetchone()[0]
        products, pools = [], set()
        for mapping in mappings:
            ecommerce_id = mapping['ecommerce_id']
            row = db.execute("""SELECT c.item_id,c.strain_id,i.available_quantity,c.provider,c.site_key,
                    c.external_product_id,c.external_variation_id,c.external_sku,s.pool_key,s.is_owner
                FROM public.mp_ecommerce_catalog_inventory() c JOIN public.mp_commerce_inventory() i
                USING(ecommerce_id) JOIN public.mp_inventory_specs() s USING(ecommerce_id) WHERE c.ecommerce_id=%s""", (ecommerce_id,)).fetchone()
            if not row:
                raise ValueError('Exact MP Woo mapping required')
            parent_id = _owned(mapping, site, *row[3:10], pools)
            represented = db.execute("""SELECT external_order_id,line_id,sum(quantity)::bigint FROM (
                SELECT external_order_id,line_id,quantity FROM public.mp_commerce_reservations
                 WHERE provider='woocommerce' AND site_key=%s AND ecommerce_id=%s
                UNION ALL
                SELECT p.external_order_id,p.line_id,count(*) FROM public.mp_commerce_shipped_units p
                 JOIN public.mp_commerce_orders o USING(provider,site_key,external_order_id)
                 CROSS JOIN LATERAL jsonb_array_elements(o.snapshot->'lines') x
                 WHERE p.provider='woocommerce' AND p.site_key=%s AND x->>'line_id'=p.line_id
                   AND (x->>'ecommerce_id')::bigint=%s GROUP BY p.external_order_id,p.line_id
                ) x GROUP BY external_order_id,line_id""", (site, ecommerce_id, site, ecommerce_id)).fetchall()
            products.append(dict(woo_id=int(mapping['woo_id']), parent_woo_id=parent_id, sku=mapping['sku'],
                source_key=mapping['source_key'], available=row[2],
                represented={f'{order}:{line}':qty for order, line, qty in represented}))
    if not products:
        raise ValueError('Explicit published Woo mappings required')
    return dict(revision=revision, products=products)


def publish(mp, erp, config, request=woo_request):
    from catalog_mapping import SUPPORTED_CATALOG_MODES, load_reviewed_cohort
    mode = config.get('catalog_mode', 'legacy_24')
    if mode not in SUPPORTED_CATALOG_MODES:
        raise ValueError(f'Unsupported catalog_mode: {mode}')
    site = config.get('site_key', 'danks.store')
    outcomes = deliver_dispatches(mp, erp, config, request)
    from catalog_mapping import publication_guard
    with publication_guard(mp):
        return _stock(mp, config, request, site, mode, outcomes)


def _stock(mp, config, request, site, mode, outcomes):
    from catalog_mapping import confirm_stock, load_reviewed_cohort, record_stock_visibility
    cohort = load_reviewed_cohort(mp, config, site=site)
    with mp.connect() as db:
        db.execute('SELECT public.mp_commerce_release_picks()')
    if mode == 'dynamic_reviewed':
        active = cohort['active_mappings']
        disable_pending = cohort['disable_pending_mappings']
        stock = inventory_snapshot(mp, active, site) if active else {'revision': 0, 'products': []}
        if not active and disable_pending:
            with mp.connect() as db:
                rev = db.execute("SELECT nextval('public.mp_commerce_inventory_revision')").fetchone()[0]
                stock = {'revision': int(rev), 'products': []}
        for drow in disable_pending:
            stock['products'].append(dict(
                woo_id=int(drow['woo_id']),
                parent_woo_id=int(drow.get('parent_woo_id') or 0),
                sku=drow['sku'],
                source_key=drow['source_key'],
                available=0,
                represented={},
                disable_pending=True,
            ))
        if not stock['products']:
            return dict(dispatches=outcomes, inventory={'status': 'no_active_mappings', 'count': 0})
        result = request(config['woo_origin'], os.environ['WOO_MP_AUTHORIZATION'], 'POST', '/inventory', stock)
        confirm_stock(mp, site, stock, active, disable_pending, result, "mp-publication")
        # Visibility is reported after the stock receipt is durable and never fails it.
        visibility = record_stock_visibility(mp, site, active, result, "mp-publication")
        return dict(dispatches=outcomes, inventory=result, visibility=visibility)
    stock = inventory_snapshot(mp, config['published_inventory'], site)
    result = request(config['woo_origin'], os.environ['WOO_MP_AUTHORIZATION'], 'POST', '/inventory', stock)
    return dict(dispatches=outcomes, inventory=result)
