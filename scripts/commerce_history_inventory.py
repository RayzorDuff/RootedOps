"""Offline anti-join of original private cutover receipts. Never infer live state."""
from collections import Counter
import json
from pathlib import Path
import sys
from commerce_history_cutover import digest, money


def index(rows, key):
    result = {}
    for row in rows:
        value = str(row.get(key) or '').strip()
        if not value or value in result:
            raise ValueError('Missing or duplicate ' + key)
        result[value] = row
    return result


def reconcile(source, review, woo, erp):
    if not source['orders'] or review['source_sha'] != digest(source):
        raise ValueError('Source archive changed')
    orders = index(source['orders'], 'id')
    plans = index(review['orders'], 'id')
    web = index(woo, 'source_id')
    sales = index(erp, 'source_id')
    index(woo, 'woo_id')
    index(erp, 'sales_order')
    if (set(orders) != set(plans) or (set(web) | set(sales)) - set(orders)
            or any(r['result'] not in ('created', 'reused') for r in woo + erp)):
        raise ValueError('Unexplained receipt or review population')
    rows = []
    for oid, raw in sorted(orders.items()):
        plan = plans[oid]
        key = 'ecwid:' + str(source['store_id']) + ':order:' + oid
        if (plan['source_key'] != key or money(plan['total']) != money(raw['total'])
                or plan['source_payment'] != raw['paymentStatus']
                or plan['source_fulfillment'] != raw['fulfillmentStatus']
                or set(index(plan['lines'], 'id')) != set(index(raw['items'], 'id'))):
            raise ValueError('Source and reviewed sale differ')
        rows.append(dict(source_key=key, erp_key=plan['erp_key'], woo=web.get(oid, {}).get('woo_id'),
                         sales_order=sales.get(oid, {}).get('sales_order'), total=plan['total'],
                         currency=raw.get('currency'), payment=raw['paymentStatus'],
                         fulfillment=raw['fulfillmentStatus'], decision='hold_for_readback'))
    return rows


if __name__ == '__main__':
    root = Path(sys.argv[1])
    archive = root / 'history-review'
    records = reconcile(*(json.loads(path.read_bytes()) for path in [
        root / 'ecwid-source.json', archive / 'review.json',
        archive / 'woo-result.json', archive / 'erp-result.json']))
    print(dict(orders=len(records), missing_woo=sum(not r['woo'] for r in records),
               missing_erp=sum(not r['sales_order'] for r in records),
               missing_currency=sum(not r['currency'] for r in records),
               statuses=Counter((r['payment'], r['fulfillment']) for r in records)))
