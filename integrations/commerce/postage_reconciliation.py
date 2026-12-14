"""Project MP actual-postage outbox references to ERP drafts once; no purchase or stock edits."""
import hmac
import hashlib
import json
from decimal import Decimal
from urllib.parse import quote
from staging_origin import staging_pair

ACTUAL_PROVENANCE = frozenset({'production', 'manual_actual'})
PRODUCTION_ERP = 'https://erp.danks.store'
PRODUCTION_WOO = 'danks.store'


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def verify_erp_readback(erp, data, result):
    identity = [data['site_key'], data['reference']]
    key = hashlib.sha256(canonical(['mp_postage', identity])).hexdigest()
    receipt = erp.request(erp.base + '/api/resource/Commerce%20External%20Receipt/' + key,
                          erp.authorization)['data']
    scope = ('external_order_id', 'box_id', 'kind')
    if (receipt.get('name') != key
            or receipt.get('fingerprint') != hashlib.sha256(canonical(data)).hexdigest()
            or json.loads(receipt['result']) != result
            or any(result.get(field) != data[field] for field in scope)):
        raise ValueError('ERP postage readback does not match the immutable cost event')
    if result['status'] == 'no_cost':
        return
    name = result['journal_entry']
    journal = erp.request(erp.base + '/api/resource/Journal%20Entry/' + quote(name, safe=''),
                          erp.authorization)['data']
    debit, credit = result['expense_account'], result['funding_account']
    if data['kind'] == 'refund':
        debit, credit = credit, debit
    amount = Decimal(data['amount'])
    expected = sorted([(debit, amount, Decimal(0)), (credit, Decimal(0), amount)])
    actual = sorted((row['account'], Decimal(str(row['debit_in_account_currency'] or 0)),
                     Decimal(str(row['credit_in_account_currency'] or 0)))
                    for row in journal['accounts'])
    remark_suffix = (
        f"; owner_distribution [{result.get('review_reference')}] (verify inventory valuation & use-tax review)"
        if result.get('classification') == 'owner_distribution' else ''
    )
    remark = (f"MushroomProcess actual {data['kind']} {data['reference']}; "
              f"carrier {data['carrier_reference']} [{data['carrier_environment']}]{remark_suffix}")
    if (journal.get('name') != name or journal.get('docstatus') != 0
            or journal.get('company') != result['company'] or journal.get('user_remark') != remark
            or actual != expected):
        raise ValueError('ERP postage journal readback does not match the accounting draft')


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
    signature = hmac.digest(secret.encode(), canonical(data), 'sha256').hex()
    try:
        result = erp.request(erp.base + '/api/method/rootedops_commerce.postage.record', erp.authorization, 'POST',
                             {'payload': json.dumps(data), 'signature': signature})['message']
        if (result.get('reference') != reference or result.get('amount') != data['amount']
                or result.get('docstatus') != 0
                or result.get('carrier_environment') != cost_env
                or (result.get('status') != 'draft_for_review' or not result.get('journal_entry'))
                and not (result.get('status') == 'no_cost' and data['amount'] == '0.00' and not result.get('journal_entry'))):
            raise ValueError('ERP draft accounting receipt mismatch')
        if production:
            verify_erp_readback(erp, data, result)
    except Exception:
        with mp.connect() as db:
            db.execute("UPDATE public.mp_shipping_cost_events SET attempts=attempts+1,last_error='ERP postage reconciliation failed; retry same reference' WHERE reference=%s AND carrier_environment IN ('production','manual_actual')", (reference,))
            db.commit()
        raise
    with mp.connect() as db:
        db.execute("UPDATE public.mp_shipping_cost_events SET acknowledged_at=now(),attempts=attempts+1,last_error=NULL WHERE reference=%s AND carrier_environment IN ('production','manual_actual')", (reference,))
        db.commit()
    return result


def reconcile_pending(mp, erp, secret, *, production=False, limit=50):
    """Reconcile all eligible unacknowledged actual postage/refund events without blocking on held items."""
    if not isinstance(secret, str) or len(secret) < 32:
        raise ValueError('Private postage proof key required')
    with mp.connect() as db:
        rows = db.execute(
            """SELECT c.reference, b.last_error
               FROM public.mp_shipping_actual_cost_events c
               JOIN public.mp_shipping_boxes b ON b.id = c.box_id
               WHERE c.acknowledged_at IS NULL
               ORDER BY b.created_at, c.reference
               LIMIT %s""",
            (int(limit),),
        ).fetchall()
    outcomes = []
    for reference, box_error in rows:
        if box_error:
            outcomes.append(dict(reference=reference, status='variance_review_required'))
            continue
        try:
            res = reconcile_postage(mp, erp, reference, secret, production=production)
            outcomes.append(dict(reference=reference, status='acknowledged',
                                 journal_entry=res.get('journal_entry'),
                                 classification=res.get('classification', 'business_postage')))
        except ValueError as err:
            outcomes.append(dict(reference=reference, status='accounting_review_required',
                                 reason=str(err)[:200]))
        except Exception as err:
            outcomes.append(dict(reference=reference, status='retryable_error',
                                 error=type(err).__name__))
    return outcomes


if __name__=='__main__':
    import argparse
    import os
    from urllib.parse import urlsplit
    from runtime import connect_test
    from inbox import PostgresInventory, ReviewedERP
    from ecwid_migrate import api
    from production_order import connector
    parser=argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--reference')
    group.add_argument('--reconcile-all', action='store_true')
    parser.add_argument('--limit', type=int, default=50)
    parser.add_argument('--erp-url',required=True)
    parser.add_argument('--production-database', help='Enable production mode for this exact reviewed MP database name')
    args=parser.parse_args()
    production = args.production_database is not None
    if production and args.erp_url != PRODUCTION_ERP:
        parser.error('Production mode requires the exact production ERP URL')
    erp = ReviewedERP(args.erp_url, os.environ['ERP_AUTHORIZATION'], {}, api, production=production)
    if production:
        connect = connector(os.environ['MP_POSTAGE_DSN'], args.production_database)
    else:
        connect = connect_test(os.environ['MP_TEST_DSN'])
    mp = PostgresInventory(connect, erp_site=urlsplit(erp.base).hostname, production=production)
    if args.reconcile_all:
        result = reconcile_pending(mp, erp, os.environ['COMMERCE_POSTAGE_EVIDENCE_KEY'],
                                   production=production, limit=args.limit)
    else:
        result = reconcile_postage(mp, erp, args.reference, os.environ['COMMERCE_POSTAGE_EVIDENCE_KEY'],
                                   production=production)
    print(json.dumps(result))
