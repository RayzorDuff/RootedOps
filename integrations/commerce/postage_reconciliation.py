"""Project MP actual-postage outbox references to ERP drafts once; no purchase or stock edits."""
import hmac
import json
from staging_origin import staging_pair

ACTUAL_PROVENANCE = frozenset({'production', 'manual_actual'})
PRODUCTION_ERP = 'https://erp.danks.store'
PRODUCTION_WOO = 'danks.store'


def reconcile_postage(mp, erp, reference, secret, *, production=False):
    if not reference or not isinstance(secret, str) or len(secret) < 32:
        raise ValueError('Immutable cost reference and private proof key required')
    with mp.connect() as db:
        row = db.execute("""SELECT b.provider,b.site_key,b.external_order_id,c.reference,c.kind,c.amount,c.currency,
            c.carrier_reference,b.id::text,c.carrier_environment,b.carrier_environment
            FROM public.mp_shipping_actual_cost_events c
            JOIN public.mp_shipping_boxes b ON b.id=c.box_id WHERE c.reference=%s""", (reference,)).fetchone()
    if not row:
        raise ValueError('Persisted actual postage/refund receipt with verified provenance required')
    columns = (
        'provider', 'site_key', 'external_order_id', 'reference', 'kind',
        'amount', 'currency', 'carrier_reference', 'box_id', 'carrier_environment',
    )
    if len(row) != 11:
        raise ValueError('Immutable production or manual_actual carrier provenance required')
    cost_env, box_env = row[9], row[10]
    if cost_env not in ACTUAL_PROVENANCE or box_env != cost_env:
        raise ValueError('Immutable production or manual_actual carrier provenance required')
    data = dict(zip(columns, row[:10]))
    data['amount'] = format(data['amount'], '.2f')
    if production:
        if erp.base.rstrip('/') != PRODUCTION_ERP or data['site_key'] != PRODUCTION_WOO:
            raise ValueError('Production postage reconciliation requires matched production ERP and WooCommerce sites')
    else:
        staging_pair(erp.base, 'https://' + data['site_key'])
    signature = hmac.digest(secret.encode(), json.dumps(data, sort_keys=True, separators=(',', ':')).encode(), 'sha256').hex()
    try:
        result = erp.request(erp.base + '/api/method/rootedops_commerce.postage.record', erp.authorization, 'POST',
                             {'payload': json.dumps(data), 'signature': signature})['message']
        if (result.get('reference') != reference or result.get('amount') != data['amount']
                or result.get('docstatus') != 0
                or result.get('carrier_environment') not in (None, cost_env)
                or (result.get('status') != 'draft_for_review' or not result.get('journal_entry'))
                and not (result.get('status') == 'no_cost' and data['amount'] == '0.00' and not result.get('journal_entry'))):
            raise ValueError('ERP draft accounting receipt mismatch')
    except Exception:
        with mp.connect() as db:
            db.execute("UPDATE public.mp_shipping_cost_events SET attempts=attempts+1,last_error='ERP postage reconciliation failed; retry same reference' WHERE reference=%s AND carrier_environment IN ('production','manual_actual')", (reference,))
            db.commit()
        raise
    with mp.connect() as db:
        db.execute("UPDATE public.mp_shipping_cost_events SET acknowledged_at=now(),attempts=attempts+1,last_error=NULL WHERE reference=%s AND carrier_environment IN ('production','manual_actual')", (reference,))
        db.commit()
    return result


if __name__=='__main__':
    import argparse
    import os
    from urllib.parse import urlsplit
    from runtime import connect_test
    from inbox import PostgresInventory, ReviewedERP
    from ecwid_migrate import api
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reference',required=True)
    parser.add_argument('--erp-url',required=True)
    args=parser.parse_args()
    # Existing runtime guards require explicit staging opt-in and a local disposable DB.
    erp=ReviewedERP(args.erp_url,os.environ['ERP_AUTHORIZATION'],{},api)
    mp=PostgresInventory(connect_test(os.environ['MP_TEST_DSN']),erp_site=urlsplit(erp.base).hostname)
    print(json.dumps(reconcile_postage(mp,erp,args.reference,os.environ['COMMERCE_POSTAGE_EVIDENCE_KEY'])))
